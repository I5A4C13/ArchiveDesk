"""Local ExtractorX password list exporter for Windows."""
import argparse
import codecs
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from pdfminer.high_level import extract_pages
from pdfminer.layout import LAParams, LTContainer, LTTextLine


LABEL = re.compile(r"^[ \t\u3000]*Password[:\uff1a][ \t]?", re.IGNORECASE | re.ASCII)
EXPORT_PREFIX = "ExtractorX-export-"


def password(line):
    m = LABEL.match(line)
    if m:
        value = line[m.end():]
        if not value:
            raise InputProblem("Missing password on the label line")
        return value


def text_lines(path, encoding):
    data = path.read_bytes()
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        encoding = "utf-32"
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    elif data.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
    content = data.decode(encoding)
    if "\x00" in content:
        raise InputProblem("Null character in text file; check its encoding")
    yield from re.split(r"\r\n|\r|\n", content)


def layout_lines(node):
    if isinstance(node, LTTextLine):
        yield node.get_text().removesuffix("\n")
    elif isinstance(node, LTContainer):
        for child in node:
            yield from layout_lines(child)


def read_file(path, encoding, warn):
    if path.suffix.lower() == ".txt":
        return [v for line in text_lines(path, encoding) if (v := password(line)) is not None]
    result = []
    params = LAParams(char_margin=1.5, boxes_flow=None)
    for number, page in enumerate(extract_pages(path, laparams=params), 1):
        lines = list(layout_lines(page))
        if not any(line.strip() for line in lines):
            warn(f"Page {number} has no readable text")
        for line in lines:
            value = password(line)
            if value is not None:
                if "\ufffd" in value or re.search(r"\(cid:\d+\)", value):
                    raise InputProblem(f"Undecodable password glyph on page {number}")
                result.append(value)
    return result


def export(source, encoding):
    unique = {}
    issues = 0
    count = 0

    def walk_error(error):
        nonlocal issues
        issues += 1
        print(f"[Cannot read folder] {error.filename} ({type(error).__name__})")

    for folder, dirs, names in os.walk(source, onerror=walk_error):
        dirs.sort()
        for name in sorted(names):
            path = Path(folder, name)
            if path.suffix.lower() not in {".pdf", ".txt"}:
                continue
            if (name == "passwords.txt" and path.parent.name.startswith(EXPORT_PREFIX)
                    and (path.parent / ".extractorx-export").is_file()):
                continue
            count += 1
            relative = path.relative_to(source)
            warnings = []
            try:
                values = read_file(path, encoding, warnings.append)
            except Exception as error:
                # Library exceptions may contain input fragments. Never print them.
                issues += 1
                detail = str(error) if type(error) is InputProblem else type(error).__name__
                print(f"[Read error] {relative} | Excluded | {detail}")
                continue
            before = len(unique)
            unique.update(dict.fromkeys(values))
            print(f"{relative} | {len(values)} entries | {len(unique)-before} new")
            if not values:
                warnings.append("No Password labels found")
            for message in warnings:
                issues += 1
                print(f"  [Review] {message}")
    print(f"Scanned {count} files. Unique passwords: {len(unique)}. Issues: {issues}.")
    if not unique:
        print("No passwords to export.")
        return 1
    directory = Path(tempfile.mkdtemp(prefix=EXPORT_PREFIX + datetime.now().strftime("%Y%m%d-%H%M%S-"),
                                      dir=source))
    (directory / ".extractorx-export").touch()
    temporary = directory / "passwords.tmp"
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            for value in unique:
                stream.write(value + "\n")
        temporary.rename(directory / "passwords.txt")
    finally:
        temporary.unlink(missing_ok=True)
    print("Exported to:", directory / "passwords.txt")
    return 2 if issues else 0


class InputProblem(ValueError):
    pass


def main():
    import logging
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    logging.getLogger("pdfminer").addHandler(logging.NullHandler())
    logging.getLogger("pdfminer").propagate = False
    parser = argparse.ArgumentParser(description="Extract passwords from PDF and text files")
    parser.add_argument("folder", nargs="?", type=Path)
    parser.add_argument("--encoding", default="utf-8", help="Encoding for text files without a BOM")
    args = parser.parse_args()
    source = args.folder
    if source is None:
        from tkinter import Tk, filedialog
        root = Tk()
        root.withdraw()
        selected = filedialog.askdirectory(title="Choose the password list folder", mustexist=True)
        root.destroy()
        if not selected:
            print("Canceled.")
            return 0
        source = Path(selected)
    if not source.is_dir():
        parser.error("Select a folder")
    return export(source.resolve(), args.encoding)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except OSError as error:
        print(f"Operation failed ({type(error).__name__}). Check output permissions and free space.")
        raise SystemExit(1)
