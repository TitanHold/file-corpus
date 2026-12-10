#!/usr/bin/env python3
"""
make_sources.py: write the hand-specified files of the config-edge corpus to source/spec.json.

spec.json is what every file is written from, and it is the ground truth: what each document's
outline is (title, headings, code blocks, links), what each configuration file means once parsed,
which files a patch changes and how, what a checksum list or a log line holds. Readers are checked
against these intentions, not against what some other tool made of the files.

Usage:  python3 source/make_sources.py   (rewrites source/spec.json)

Everything is synthetic. Names, hosts and addresses use example.org and documentation ranges; the
one value that looks like a credential (`API_TOKEN` in the .env file) says that it is not one.

Each item has `text` (written with `\\n` line ends, then converted to the item's `newline` and
encoded with its `encoding`), or `parts` (a list of text and byte pieces, for files whose bytes are
the point, such as mixed line ends or invalid UTF-8). `expect` is what a reader must find.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
ITEMS: List[Dict] = []


def item(id: str, file: str, kind: str, covers: List[str], text: str = None, *, encoding: str = "utf-8",
         newline: str = "LF", parts: List = None, expect: Dict = None, valid: bool = True,
         invalid_because: str = None, **extra) -> Dict:
    it = {"id": id, "file": file, "kind": kind, "covers": covers, "encoding": encoding, "newline": newline}
    if text is not None:
        it["text"] = text
    if parts is not None:
        it["parts"] = [p if isinstance(p, str) else {"b64": base64.b64encode(p).decode()} for p in parts]
    it["valid"] = valid
    if invalid_because:
        it["invalid_because"] = invalid_because
    it["expect"] = expect or {}
    it.update(extra)
    ITEMS.append(it)
    return it


def outline(title=None, headings=(), code=(), links=()) -> Dict:
    return {"outline": {"title": title, "headings": [list(h) for h in headings], "code": [list(c) for c in code],
                        "links": list(links)}}


# ================================================================ documentation markup

item("m01-commonmark-gfm", "markup/m01-commonmark-gfm.md", "markdown", [
    "YAML front matter with the title; ATX headings with closing #s; setext level 1 and 2",
    "`\\#` and `#5` (no space) are not headings; `#` inside inline code and inside a fenced block is not a heading",
    "a backtick fence, a tilde fence holding a backtick fence, an indented code block",
    "inline, titled, reference and autolinks; a link inside a nested list; a GFM table; an HTML block whose link "
    "is raw HTML, not a Markdown link"],
    """---
title: Corpus Markdown edge cases
tags: [corpus, markdown]
---

# Overview #

Plain paragraph with `inline # code`, a [link](https://example.org/a "Title"),
a reference [link][ref] and an autolink <https://example.org/auto>.

\\# not a heading

#5 not a heading either

Setext level one
================

Setext level two
----------------

## Code blocks

```python
print("# not a heading")
```

~~~~text
```
nested fence
```
~~~~

    indented code
    second line

### Lists and *tables*

- item one
  - nested item with [inner](./docs/inner.md)
- item two

| Column | Value |
| ------ | ----: |
| a      |     1 |
| b      |     2 |

<div align="center">
  <a href="https://example.org/html">raw HTML link</a>
</div>

[ref]: https://example.org/ref
""",
    expect=outline("Corpus Markdown edge cases",
                   [(1, "Overview"), (1, "Setext level one"), (2, "Setext level two"), (2, "Code blocks"),
                    (3, "Lists and tables")],
                   [("python", 'print("# not a heading")'), ("text", "```\nnested fence\n```"),
                    (None, "indented code\nsecond line")],
                   ["https://example.org/a", "https://example.org/ref", "https://example.org/auto",
                    "./docs/inner.md"]))

item("m02-mdx", "markup/m02-mdx.mdx", "mdx", [
    "MDX: ESM import/export lines, a JSX component wrapping Markdown, a `{/* */}` expression comment",
    "headings, a fenced PowerShell block and a link around them"],
    """import { Callout } from "../components/Callout";
export const meta = { title: "Install" };

# Install the image

<Callout type="warning">
  Back up the disk first. {meta.title}
</Callout>

## Write the image

```powershell
Expand-Archive .\\disk.vhdx.zip
```

{/* MDX comment, not text */}

See [the wiki](https://example.org/wiki/install).
""",
    expect=outline(None, [(1, "Install the image"), (2, "Write the image")],
                   [("powershell", "Expand-Archive .\\disk.vhdx.zip")], ["https://example.org/wiki/install"]))

item("m03-bom-crlf", "markup/m03-bom-crlf.md", "markdown", [
    "a UTF-8 BOM right before the first `#` (a reader that keeps the BOM misses the first heading); CRLF; "
    "French text"],
    """# Résumé des étapes

Texte avec des accents : « guillemets ».

Deuxième titre
--------------

```sh
echo "fin"
```
""", encoding="utf-8-sig", newline="CRLF",
    expect=outline(None, [(1, "Résumé des étapes"), (2, "Deuxième titre")], [("sh", 'echo "fin"')], []))

item("r01-restructuredtext", "markup/r01-restructuredtext.rst", "rst", [
    "a document title with overline and underline, promoted to the title; a field list (docinfo)",
    "section levels decided by the order adornment styles first appear (`=`, `-`, `~`), not by the character",
    "named, anonymous (`__`) and indirect hyperlink targets",
    "an expanded `::` literal block, a `code-block` directive, a `note` directive, a comment whose second line "
    "looks like an underline"],
    """=====================
 Corpus reST example
=====================

:Author: file-corpus
:Version: 1.0

Introduction
============

A paragraph with a `hyperlink <https://example.org/rst>`_, an
anonymous one `here <https://example.org/anon>`__ and a reference to Python_.

.. _Python: https://www.python.org/

Literal blocks
--------------

An expanded literal block follows::

    $ make check
    ALL OK

.. code-block:: python

   import tomllib
   print(tomllib.loads("a = 1"))

.. note::

   A directive, not a section.

.. This is a comment
   ===================

Second section
==============

Sub-section with *emphasis*
---------------------------

Deeper
~~~~~~

Text.
""",
    expect=outline("Corpus reST example",
                   [(1, "Introduction"), (2, "Literal blocks"), (1, "Second section"),
                    (2, "Sub-section with emphasis"), (3, "Deeper")],
                   [(None, "$ make check\nALL OK"), ("python", 'import tomllib\nprint(tomllib.loads("a = 1"))')],
                   ["https://example.org/rst", "https://example.org/anon", "https://www.python.org/"]))

item("a01-asciidoc", "markup/a01-asciidoc.adoc", "asciidoc", [
    "AsciiDoc: a `=` document title, attribute entries, `==`/`===` sections",
    "`==` inside a listing block, a line comment and a block comment are not headings",
    "a URL macro with text, a `link:` macro to a relative page; an `include::` directive is not a link"],
    """= Build notes
:toc: left
:source-highlighter: rouge

// A line comment: == not a heading

== Build

Run the build on a Linux VM, see https://example.org/build[the build guide].

[source,bash]
----
== this line is inside a listing block
./build_image --board=amd64-generic
----

=== Verify

////
== inside a block comment
////

include::partials/verify.adoc[]

link:relative/page.html[Relative page]

== Ship

Done.
""",
    expect=outline("Build notes", [(1, "Build"), (2, "Verify"), (1, "Ship")],
                   [("bash", "== this line is inside a listing block\n./build_image --board=amd64-generic")],
                   ["https://example.org/build", "relative/page.html"]))

item("man01-roff", "markup/man01-corpus-verify.8", "man", [
    "a man(7) page: `.TH`, `.SH`, `.SS` with a quoted argument, `.TP` paragraphs, `.B`/`.I`, `\\fB...\\fR` font escapes",
    "`\\-` (a real hyphen-minus, which a copied command needs) and `\\(em`; a `.\\\"` comment",
    "a `.nf`/`.fi` example block; a `.UR`/`.UE` link"],
    """.\\" Man page for corpus-verify, a made-up command.
.TH CORPUS-VERIFY 8 "2026-12-10" "file-corpus 1.0" "System Administration"
.SH NAME
corpus-verify \\- check a disk image against its manifest
.SH SYNOPSIS
.B corpus-verify
[\\fB\\-\\-strict\\fR]
.I image
.SH DESCRIPTION
.B corpus-verify
reads \\fIimage\\fP and compares every file \\(em including symlinks \\(em with the manifest.
.SS "Exit status"
.TP
.B 0
All files match.
.TP
.B 1
A file differs.
.SH EXAMPLE
.nf
corpus-verify \\-\\-strict disk.img
echo $?
.fi
.SH SEE ALSO
.UR https://example.org/corpus
the corpus home page
.UE
""",
    expect=outline("CORPUS-VERIFY(8)", [(1, "NAME"), (1, "SYNOPSIS"), (1, "DESCRIPTION"), (2, "Exit status"),
                                         (1, "EXAMPLE"), (1, "SEE ALSO")],
                   [(None, "corpus-verify --strict disk.img\necho $?")], ["https://example.org/corpus"]))

item("dbk01-docbook-refentry", "markup/dbk01-docbook-refentry.xml", "docbook", [
    "a DocBook 5 `refentry` (the source many Linux man pages are built from): refmeta, refnamediv, a "
    "refsynopsisdiv with cmdsynopsis, nested refsect1/refsect2",
    "XML namespaces, `xlink:href` links, `&amp;` and a numeric character reference, a CDATA section in a "
    "programlisting"],
    """<?xml version="1.0" encoding="UTF-8"?>
<refentry xmlns="http://docbook.org/ns/docbook" xmlns:xlink="http://www.w3.org/1999/xlink" version="5.0" xml:id="corpus-verify">
  <refmeta>
    <refentrytitle>corpus-verify</refentrytitle>
    <manvolnum>8</manvolnum>
  </refmeta>
  <refnamediv>
    <refname>corpus-verify</refname>
    <refpurpose>check a disk image against its manifest</refpurpose>
  </refnamediv>
  <refsynopsisdiv>
    <cmdsynopsis><command>corpus-verify</command> <arg choice="opt"><option>--strict</option></arg> <arg choice="plain"><replaceable>image</replaceable></arg></cmdsynopsis>
  </refsynopsisdiv>
  <refsect1>
    <title>Description</title>
    <para>Compares files &amp; links with the manifest &#x2014; see <link xlink:href="https://example.org/corpus">the corpus</link>.</para>
    <refsect2>
      <title>Exit status</title>
      <para>0 when everything matches.</para>
    </refsect2>
  </refsect1>
  <refsect1>
    <title>Example</title>
    <programlisting language="sh"><![CDATA[corpus-verify --strict disk.img && echo "<ok>"]]></programlisting>
  </refsect1>
</refentry>
""",
    expect=outline("corpus-verify(8)", [(1, "Description"), (2, "Exit status"), (1, "Example")],
                   [("sh", 'corpus-verify --strict disk.img && echo "<ok>"')], ["https://example.org/corpus"]))

item("h01-html5", "markup/h01-html5.html", "html", [
    "HTML5: a title with entities; `<h1>` text inside `<script>`, `<style>` and a comment is not a heading",
    "unclosed `<p>`s; a heading whose tag and text span lines (whitespace collapses); `&nbsp;` (stays U+00A0) and "
    "named entities in a heading",
    "`<pre><code class=\"language-sh\">` with escaped `<` `>` `&` and leading spaces kept",
    "absolute, relative-with-fragment and `mailto:` links; an `<a>` without `href` is not a link"],
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Corpus &amp; HTML &mdash; edge cases</title>
<style>h1 { color: red } /* <h1>not a heading</h1> */</style>
<script>document.write("<h1>not a heading</h1>");</script>
</head>
<body>
<!-- <h2>commented out</h2> -->
<h1>Top <em>level</em></h1>
<p>Unclosed paragraph with a <a href="https://example.org/html">link</a>
<p>Second paragraph, relative <a href="docs/page.html#frag">link</a> and an anchor without href <a name="x">here</a>.
<h2
  id="multi">Heading split
  across lines</h2>
<pre><code class="language-sh">ls -l &lt;dir&gt;
  indented &amp; kept</code></pre>
<h3>Non-breaking&nbsp;space &amp; caf&eacute;</h3>
<p><a href="mailto:corpus@example.org">mail</a></p>
</body>
</html>
""",
    expect=outline("Corpus & HTML — edge cases",
                   [(1, "Top level"), (2, "Heading split across lines"), (3, "Non-breaking space & café")],
                   [("sh", "ls -l <dir>\n  indented & kept")],
                   ["https://example.org/html", "docs/page.html#frag", "mailto:corpus@example.org"]))

item("h02-windows-1252", "markup/h02-windows-1252.html", "html", [
    "an HTML page in windows-1252 declared only by `<meta http-equiv=\"Content-Type\">`: curly quotes (0x93/0x94), "
    "the euro sign (0x80), an en dash, an ellipsis and Latin-1 letters. A reader that assumes UTF-8 fails or "
    "shows U+FFFD"],
    """<!DOCTYPE html>
<html><head>
<meta http-equiv="Content-Type" content="text/html; charset=windows-1252">
<title>“Smart quotes” cost €5 – naïve</title>
</head><body>
<h1>Café “menu”</h1>
<p>Price: 5 € … <a href="https://example.org/menu">menu</a></p>
</body></html>
""", encoding="windows-1252",
    expect=dict(outline("“Smart quotes” cost €5 – naïve", [(1, "Café “menu”")], [],
                        ["https://example.org/menu"]), declared_charset="windows-1252"))

RFC_PAGE1 = """
Internet Engineering Task Force                                  Corpus
Request for Comments: 99999                                  file-corpus
Category: Informational                                    December 2026


                  A Corpus Example in RFC Text Format

Abstract

   This document shows the plain-text layout of an RFC: a header block,
   page breaks with running headers and footers, and numbered sections.

Table of Contents

   1.  Introduction  . . . . . . . . . . . . . . . . . . . . . . . .   1
   2.  Terminology . . . . . . . . . . . . . . . . . . . . . . . . .   2
     2.1.  Requirements Language . . . . . . . . . . . . . . . . . .   2
   3.  Security Considerations . . . . . . . . . . . . . . . . . . .   2

1.  Introduction

   Readers that turn RFC text into training data must drop the page
   footer and header lines that interrupt sentences, like this one
   which continues on the next page after a form feed and a running



Corpus                        Informational                     [Page 1]
"""
RFC_PAGE2 = """
RFC 99999                    Corpus Example                December 2026


   header.

2.  Terminology

2.1.  Requirements Language

   The key words "MUST" and "MUST NOT" in this document are to be
   interpreted as described in BCP 14 [RFC2119] [RFC8174].

      greeting = "Hello" SP name CRLF

3.  Security Considerations

   This document has no security considerations.

Corpus                        Informational                     [Page 2]
"""
item("rfc01-rfc-text", "markup/rfc01-rfc-text.txt", "rfc-text", [
    "the plain-text RFC layout: header block, table of contents with dot leaders, numbered section headings, "
    "a form feed between pages with a running footer and header that interrupt a sentence"],
    parts=[RFC_PAGE1, "\f", RFC_PAGE2],
    expect={"pages": 2, "toc_entries": 4,
            "sections": [["1", "Introduction"], ["2", "Terminology"], ["2.1", "Requirements Language"],
                         ["3", "Security Considerations"]],
            "joined_sentence": "which continues on the next page after a form feed and a running header."})

item("abnf01-grammar", "markup/abnf01-grammar.abnf", "abnf", [
    "ABNF (RFC 5234) with CRLF line ends as the RFC requires; `=/` incremental alternatives; comments; a rule "
    "continued on an indented line; `%s\"...\"` case-sensitive strings (RFC 7405); `%x41-5A` ranges and "
    "`%d13.10` concatenations; core rules used without being defined"],
    """; Corpus ABNF example (RFC 5234, case-sensitive strings from RFC 7405)
greeting    = salutation SP name [ "," SP title ] CRLF
salutation  = %s"Hello" / %s"Hi"
salutation  =/ "Bonjour"          ; incremental alternative, case-insensitive
name        = 1*( ALPHA / DIGIT / "-" )
title       = "Dr." / "Prof."
            / "Mx."               ; continuation line
version     = 1*DIGIT "." 1*DIGIT
upper       = %x41-5A
crlf-only   = %d13.10
""", newline="CRLF",
    expect={"rules": ["greeting", "salutation", "name", "title", "version", "upper", "crlf-only"],
            "incremental": ["salutation"], "core_rules_used": ["ALPHA", "CRLF", "DIGIT", "SP"],
            "alternatives": {"title": ["\"Dr.\"", "\"Prof.\"", "\"Mx.\""]}})


# ================================================================ data and configuration

def tagged_note() -> str:
    return ("values use JSON, with non-JSON types tagged: {\"$date\": ...}, {\"$datetime\": ...} (with offset), "
            "{\"$datetime_local\": ...}, {\"$time\": ...}, {\"$float\": \"nan\"|\"inf\"|\"-inf\"}")


item("y01-github-workflow", "config/y01-github-workflow.yml", "yaml", [
    "a GitHub Actions workflow: the `on:` key is the boolean true in YAML 1.1 (PyYAML) and the string \"on\" in "
    "YAML 1.2", "`python-version: [3.10, \"3.12\", 3.13]`: unquoted 3.10 is the float 3.1 in every YAML version",
    "`${{ }}` expressions, a `run: |` block scalar, `ON: yes` (the mapping {true: true} in 1.1, {\"ON\": \"yes\"} in 1.2), an empty "
    "`pull_request:` (null)"],
    """name: verify
on:
  push:
    branches: [main]
  pull_request:
jobs:
  test:
    runs-on: ${{ matrix.os }}
    strategy:
      matrix:
        os: [ubuntu-latest, windows-latest]
        python-version: [3.10, "3.12", 3.13]
    steps:
      - uses: actions/checkout@v4
      - name: Run
        run: |
          python -I verify_corpus.py
          echo "done"
        env:
          ON: yes
""",
    expect={"yaml_1_2": [{"name": "verify", "on": {"push": {"branches": ["main"]}, "pull_request": None},
                          "jobs": {"test": {"runs-on": "${{ matrix.os }}", "strategy": {"matrix": {
                              "os": ["ubuntu-latest", "windows-latest"], "python-version": [3.1, "3.12", 3.13]}},
                              "steps": [{"uses": "actions/checkout@v4"},
                                        {"name": "Run", "run": "python -I verify_corpus.py\necho \"done\"\n",
                                         "env": {"ON": "yes"}}]}}}],
            "yaml_1_1": [{"name": "verify", "$true_key": {"push": {"branches": ["main"]}, "pull_request": None},
                          "jobs": {"test": {"runs-on": "${{ matrix.os }}", "strategy": {"matrix": {
                              "os": ["ubuntu-latest", "windows-latest"], "python-version": [3.1, "3.12", 3.13]}},
                              "steps": [{"uses": "actions/checkout@v4"},
                                        {"name": "Run", "run": "python -I verify_corpus.py\necho \"done\"\n",
                                         "env": {"$true_key": True}}]}}}],
            "note": "in yaml_1_1, the key \"$true_key\" stands for the boolean key true, which JSON cannot hold"})

item("y02-scalars-1-1-vs-1-2", "config/y02-scalars-1-1-vs-1-2.yaml", "yaml", [
    "plain scalars that resolve differently under YAML 1.1 (PyYAML, many older tools) and the YAML 1.2 core "
    "schema: NO/yes/off, 0755, 0o755, 010, 1:30 (sexagesimal), 2026-12-10, plus 1.10, .inf, .NaN, ~, an empty "
    "value, 0x1F and a quoted \"010\"", tagged_note()],
    """country: NO
enabled: yes
disabled: off
mode: 0755
mode_12: 0o755
duration: 1:30
version: 1.10
code: "010"
plain_010: 010
infinity: .inf
not_a_number: .NaN
nothing: ~
empty:
date: 2026-12-10
hex: 0x1F
""",
    expect={"yaml_1_1": [{"country": False, "enabled": True, "disabled": False, "mode": 493, "mode_12": "0o755",
                          "duration": 90, "version": 1.1, "code": "010", "plain_010": 8,
                          "infinity": {"$float": "inf"}, "not_a_number": {"$float": "nan"}, "nothing": None,
                          "empty": None, "date": {"$date": "2026-12-10"}, "hex": 31}],
            "yaml_1_2": [{"country": "NO", "enabled": "yes", "disabled": "off", "mode": 755, "mode_12": 493,
                          "duration": "1:30", "version": 1.1, "code": "010", "plain_010": 10,
                          "infinity": {"$float": "inf"}, "not_a_number": {"$float": "nan"}, "nothing": None,
                          "empty": None, "date": "2026-12-10", "hex": 31}]})

Y03_DOC1 = {"defaults": {"adapter": "sqlite", "timeout": 30},
            "development": {"adapter": "sqlite", "timeout": 30, "database": "dev.sqlite"},
            "test": {"adapter": "sqlite", "timeout": 5},
            "literal": "line one\n  indented two", "folded": "folded into one\nparagraph\n",
            "keep": "kept trailing newlines\n\n", "quoted": "café \"q\" \t tab", "single": "it's",
            "flow": {"a": 1, "b": ["x", "y"], "c d": None}, "multi_plain": "this plain scalar folds"}
item("y03-anchors-multidoc", "config/y03-anchors-multidoc.yaml", "yaml", [
    "anchors, aliases and the `<<` merge key (a YAML 1.1 type that YAML 1.2 parsers still apply) with an override",
    "block scalars `|-`, `>` and `|+` (kept trailing blank line); double-quoted escapes (`\\u00e9`, `\\\"`, `\\t`), "
    "a single-quoted `''`; a flow mapping with a quoted key; a plain scalar folded over two lines",
    "two documents: `...` ends the first, `---` starts the second; an alias to a scalar"],
    """# document 1
defaults: &defaults
  adapter: sqlite
  timeout: 30
development:
  <<: *defaults
  database: dev.sqlite
test:
  <<: *defaults
  timeout: 5
literal: |-
  line one
    indented two
folded: >
  folded
  into one

  paragraph
keep: |+
  kept trailing newlines

quoted: "caf\\u00e9 \\"q\\" \\t tab"
single: 'it''s'
flow: {a: 1, b: [x, y], "c d": null}
multi_plain: this plain
  scalar folds
...
---
- second document
- &item anchored
- *item
""",
    expect={"yaml_1_2": [Y03_DOC1, ["second document", "anchored", "anchored"]],
            "yaml_1_1": [Y03_DOC1, ["second document", "anchored", "anchored"]]})

item("y90-tab-indent", "config/y90-tab-indent.yaml", "yaml", [
    "*invalid:* a tab used for indentation, which YAML forbids"],
    "key:\n\tchild: 1\n", valid=False, invalid_because="line 2 is indented with a tab (YAML 1.2 section 6.1)")

item("t01-pyproject", "config/t01-pyproject.toml", "toml", [
    "TOML 1.0: quoted, empty, literal and dotted keys; a multi-line basic string with line-ending backslashes; a "
    "literal multi-line string with backslashes; an array of inline tables; a comment inside an array; an empty "
    "array", "hex/octal/binary integers with underscores, the largest int64, exponent floats, inf/-inf/nan",
    "offset (with milliseconds and with Z), local date-time, local date and local time (fractional seconds)",
    "an array of tables; a quoted non-ASCII table name and key", tagged_note()],
    """# pyproject-style TOML with every value type
"quoted key" = "value"
"" = "empty key"
'literal key' = 1
dotted.key.path = true
site."example.org" = true

[project]
name = "corpus-tools"
version = "0.1.0"
description = \"\"\"\\
  A multi-line basic string \\
  with line-ending backslashes.\"\"\"
regex = '''\\d+\\.\\d+'''
authors = [ { name = "Corpus", email = "corpus@example.org" } ]
dependencies = [
  "tomli>=2; python_version < '3.11'",  # comment inside an array
]
keywords = []

[project.optional-dependencies]
dev = ["pytest"]

[tool.numbers]
hex = 0xDEAD_BEEF
oct = 0o755
bin = 0b1101
big = 9_223_372_036_854_775_807
neg = -17
float = 6.626e-34
under = 1_000.5
pos_inf = inf
neg_inf = -inf
nan = nan

[tool.dates]
offset = 2026-12-10T08:30:00.123-05:00
utc = 2026-12-10T13:30:00Z
local_dt = 2026-12-10T08:30:00
local_date = 2026-12-10
local_time = 08:30:00.5

[[tool.matrix]]
os = "linux"

[[tool.matrix]]
os = "windows"
arch = ["x64", "arm64"]

[tool."ünïcode"]
"κλειδί" = "τιμή"
""",
    expect={"value": {
        "quoted key": "value", "": "empty key", "literal key": 1, "dotted": {"key": {"path": True}},
        "site": {"example.org": True},
        "project": {"name": "corpus-tools", "version": "0.1.0",
                    "description": "A multi-line basic string with line-ending backslashes.",
                    "regex": "\\d+\\.\\d+", "authors": [{"name": "Corpus", "email": "corpus@example.org"}],
                    "dependencies": ["tomli>=2; python_version < '3.11'"], "keywords": [],
                    "optional-dependencies": {"dev": ["pytest"]}},
        "tool": {"numbers": {"hex": 3735928559, "oct": 493, "bin": 13, "big": 9223372036854775807, "neg": -17,
                             "float": 6.626e-34, "under": 1000.5, "pos_inf": {"$float": "inf"},
                             "neg_inf": {"$float": "-inf"}, "nan": {"$float": "nan"}},
                 "dates": {"offset": {"$datetime": "2026-12-10T08:30:00.123000-05:00"},
                           "utc": {"$datetime": "2026-12-10T13:30:00+00:00"},
                           "local_dt": {"$datetime_local": "2026-12-10T08:30:00"},
                           "local_date": {"$date": "2026-12-10"}, "local_time": {"$time": "08:30:00.500000"}},
                 "matrix": [{"os": "linux"}, {"os": "windows", "arch": ["x64", "arm64"]}],
                 "ünïcode": {"κλειδί": "τιμή"}}}})

item("t90-table-twice", "config/t90-table-twice.toml", "toml", [
    "*invalid:* the same table defined twice"],
    "[server]\nport = 80\n\n[server]\nhost = \"example.org\"\n", valid=False,
    invalid_because="[server] is defined twice (TOML 1.0: tables must not be defined more than once)")

item("c01-tsconfig-jsonc", "config/c01-tsconfig.jsonc", "jsonc", [
    "JSON with comments (tsconfig, VS Code settings): line and block comments, a comment inside an array, "
    "trailing commas in objects and arrays",
    "`//` and `/*` inside strings are not comments (a glob `src/**/*.ts`, a URL, an escaped quote before `//`)"],
    """// tsconfig-style JSON with comments
{
  /* block comment */
  "compilerOptions": {
    "target": "ES2022", // trailing line comment
    "paths": { "@/*": ["./src/*"] },
    "outDir": "dist/",
    "url": "https://example.org/a//b", // "//" inside a string is not a comment
    "glob": "src/**/*.ts",
    "escaped": "quote \\" then // still string",
  },
  "include": ["src", /* inline */ "tests",],
}
""",
    expect={"value": {"compilerOptions": {"target": "ES2022", "paths": {"@/*": ["./src/*"]}, "outDir": "dist/",
                                          "url": "https://example.org/a//b", "glob": "src/**/*.ts",
                                          "escaped": "quote \" then // still string"},
                      "include": ["src", "tests"]}})

item("c02-chromium-policy", "config/c02-chromium-policy.json", "json", [
    "a Chromium managed-policy file (`/etc/chromium/policies/managed/*.json`): booleans, integers, lists, a "
    "nested `ExtensionSettings` with a `*` key, `\\u` escapes"],
    """{
  "BrowserSignin": 0,
  "SyncDisabled": true,
  "URLBlocklist": ["javascript://*", "chrome://crash"],
  "ExtensionSettings": {
    "*": { "installation_mode": "blocked" },
    "aaaabbbbccccddddeeeeffffgggghhhh": {
      "installation_mode": "force_installed",
      "update_url": "https://example.org/service/update2/crx"
    }
  },
  "HomepageLocation": "https://example.org/\\u00e9t\\u00e9"
}
""",
    expect={"value": {"BrowserSignin": 0, "SyncDisabled": True, "URLBlocklist": ["javascript://*", "chrome://crash"],
                      "ExtensionSettings": {"*": {"installation_mode": "blocked"},
                                            "aaaabbbbccccddddeeeeffffgggghhhh": {
                                                "installation_mode": "force_installed",
                                                "update_url": "https://example.org/service/update2/crx"}},
                      "HomepageLocation": "https://example.org/été"}})

item("i01-configparser-ini", "config/i01-settings.ini", "ini", [
    "INI as Python's configparser reads it: `[DEFAULT]` values inherited by every section; `=` and `:`; keys "
    "folded to lower case; `;` and `#` full-line comments; an inline `;` that is part of the value; continuation "
    "lines; an empty value; `%(name)s` interpolation (raw and interpolated); a section name with spaces"],
    """; configparser-style INI
[DEFAULT]
base_dir = /var/lib/corpus
Log_Level = INFO

[server]
host = 127.0.0.1
port: 8080
url = http://%(host)s:%(port)s/
greeting = hello ; not a comment for configparser
# a full-line comment
description = first line
    continued line
    third line
empty =

[Section With Spaces]
key = value with = sign
""",
    expect={"sections": ["server", "Section With Spaces"],
            "raw": {"DEFAULT": {"base_dir": "/var/lib/corpus", "log_level": "INFO"},
                    "server": {"host": "127.0.0.1", "port": "8080", "url": "http://%(host)s:%(port)s/",
                               "greeting": "hello ; not a comment for configparser",
                               "description": "first line\ncontinued line\nthird line", "empty": "",
                               "base_dir": "/var/lib/corpus", "log_level": "INFO"},
                    "Section With Spaces": {"key": "value with = sign", "base_dir": "/var/lib/corpus",
                                            "log_level": "INFO"}},
            "interpolated": {"server": {"url": "http://127.0.0.1:8080/"}}})

item("e01-dotenv", "config/e01-dotenv.env", "dotenv", [
    "a `.env` file as python-dotenv reads it: `export` prefix; unquoted values with spaces and a trailing "
    "comment; `#` inside an unquoted value; single quotes (no escapes); double quotes (`\\n` and `\\\"`); an "
    "empty value; `=` inside a value; a double-quoted value over two lines; `${VAR}` (left alone without "
    "interpolation, expanded with it)", "the token-like value says it is not a secret"],
    """# dotenv file (python-dotenv rules)
export APP_ENV=production
PLAIN=value with spaces   # comment after whitespace
HASH_IN_VALUE=abc#def
SINGLE='literal $HOME \\n stays'
DOUBLE="line1\\nline2 \\"quoted\\""
EMPTY=
EQUALS=a=b=c
MULTI="first
second"
EXPANDED=${APP_ENV}-suffix
API_TOKEN=changeme-not-a-real-secret
""",
    expect={"values": {"APP_ENV": "production", "PLAIN": "value with spaces", "HASH_IN_VALUE": "abc#def",
                       "SINGLE": "literal $HOME \\n stays", "DOUBLE": "line1\nline2 \"quoted\"", "EMPTY": "",
                       "EQUALS": "a=b=c", "MULTI": "first\nsecond", "EXPANDED": "${APP_ENV}-suffix",
                       "API_TOKEN": "changeme-not-a-real-secret"},
            "interpolated": {"EXPANDED": "production-suffix"}})

item("o01-os-release", "config/o01-os-release", "os-release", [
    "os-release(5): double-quoted values with `\\\"`, `\\$` and `\\\\` escapes; a single-quoted value holding "
    "double quotes; unquoted values; a comment; `ID_LIKE` as a space-separated list"],
    """NAME="Corpus OS"
ID=corpusos
ID_LIKE="chromiumos gentoo"
PRETTY_NAME='Corpus OS 1.0 "Quartz"'
VERSION="1.0 (\\"Quartz\\")"
VERSION_ID=1.0
HOME_URL="https://example.org/"
# a comment
BUG_REPORT_URL="https://example.org/bugs?a=1&b=\\$2"
ANSI_COLOR="0;38;2;60;110;180"
LOGO=corpusos-logo
VARIANT="Developer \\\\ Edition"
""",
    expect={"values": {"NAME": "Corpus OS", "ID": "corpusos", "ID_LIKE": "chromiumos gentoo",
                       "PRETTY_NAME": "Corpus OS 1.0 \"Quartz\"", "VERSION": "1.0 (\"Quartz\")", "VERSION_ID": "1.0",
                       "HOME_URL": "https://example.org/", "BUG_REPORT_URL": "https://example.org/bugs?a=1&b=$2",
                       "ANSI_COLOR": "0;38;2;60;110;180", "LOGO": "corpusos-logo", "VARIANT": "Developer \\ Edition"},
            "id_like": ["chromiumos", "gentoo"]})

item("o02-lsb-release", "config/o02-lsb-release", "lsb-release", [
    "a ChromiumOS `/etc/lsb-release`: `KEY=rest of line`, unquoted, with spaces, parentheses and braces that a "
    "shell `source` would choke on"],
    """CHROMEOS_RELEASE_APPID={DEADBEEF-0000-4000-8000-000000000001}
CHROMEOS_BOARD_APPID={DEADBEEF-0000-4000-8000-000000000001}
CHROMEOS_RELEASE_BOARD=amd64-generic
CHROMEOS_RELEASE_BRANCH_NUMBER=0
CHROMEOS_RELEASE_BUILD_TYPE=Developer Build - corpus
CHROMEOS_RELEASE_DESCRIPTION=16371.0.0 (Developer Build - corpus) developer-build amd64-generic
CHROMEOS_RELEASE_NAME=Chromium OS
CHROMEOS_RELEASE_TRACK=testimage-channel
CHROMEOS_RELEASE_VERSION=16371.0.0
GOOGLE_RELEASE=16371.0.0
CHROMEOS_AUSERVER=http://localhost:8080/update
""",
    expect={"values": {"CHROMEOS_RELEASE_APPID": "{DEADBEEF-0000-4000-8000-000000000001}",
                       "CHROMEOS_BOARD_APPID": "{DEADBEEF-0000-4000-8000-000000000001}",
                       "CHROMEOS_RELEASE_BOARD": "amd64-generic", "CHROMEOS_RELEASE_BRANCH_NUMBER": "0",
                       "CHROMEOS_RELEASE_BUILD_TYPE": "Developer Build - corpus",
                       "CHROMEOS_RELEASE_DESCRIPTION": "16371.0.0 (Developer Build - corpus) developer-build amd64-generic",
                       "CHROMEOS_RELEASE_NAME": "Chromium OS", "CHROMEOS_RELEASE_TRACK": "testimage-channel",
                       "CHROMEOS_RELEASE_VERSION": "16371.0.0", "GOOGLE_RELEASE": "16371.0.0",
                       "CHROMEOS_AUSERVER": "http://localhost:8080/update"}})

item("s01-sysctl", "config/s01-99-hardening.conf", "sysctl", [
    "sysctl.d(5): `#` and `;` comments; `/` as the separator (same as `.`); spaces around `=` or none; leading "
    "whitespace; a value with inner spaces kept; trailing spaces dropped; a `-` prefix (ignore failure); a `*` "
    "glob (systemd-sysctl)"],
    """# sysctl.d hardening (KSPP-style)
kernel.kptr_restrict = 2
kernel/dmesg_restrict=1
; semicolon comment
 net.ipv4.ip_local_port_range = 32768   60999
-net.ipv4.conf.all.rp_filter = 1
net.ipv4.conf.*.accept_redirects = 0
vm.mmap_min_addr=65536
kernel.yama.ptrace_scope = 2\x20\x20\x20
""",
    expect={"settings": [["kernel.kptr_restrict", "2", False], ["kernel.dmesg_restrict", "1", False],
                         ["net.ipv4.ip_local_port_range", "32768   60999", False],
                         ["net.ipv4.conf.all.rp_filter", "1", True], ["net.ipv4.conf.*.accept_redirects", "0", False],
                         ["vm.mmap_min_addr", "65536", False], ["kernel.yama.ptrace_scope", "2", False]],
            "note": "each setting is [key with dots, value, ignore_failure]"})

item("u01-upstart-job", "config/u01-corpusd.conf", "upstart", [
    "an Upstart job as ChromiumOS writes them: `start on` with an event expression continued inside "
    "parentheses over two lines; `stop on`; `oom score`; `respawn` and `respawn limit`; two `env` stanzas, one "
    "quoted; a `pre-start script ... end script` block with a `#` inside; an `exec` continued with a backslash"],
    """# Upstart job (ChromiumOS style)
description     "Corpus daemon"
author          "file-corpus"

start on started system-services and (stopped pre-startup or
          started boot-services)
stop on stopping system-services
oom score -100
respawn
respawn limit 3 10
env LOG_DIR=/var/log/corpus
env CORPUS_ARGS="--verbose --strict"

pre-start script
  mkdir -p "${LOG_DIR}"   # create the log directory
  chown corpus:corpus "${LOG_DIR}"
end script

exec minijail0 -u corpus -g corpus \\
  /usr/bin/corpusd ${CORPUS_ARGS}
""",
    expect={"stanzas": [["description", "Corpus daemon"], ["author", "file-corpus"],
                        ["start on", "started system-services and (stopped pre-startup or started boot-services)"],
                        ["stop on", "stopping system-services"], ["oom score", "-100"], ["respawn", ""],
                        ["respawn limit", "3 10"], ["env", "LOG_DIR=/var/log/corpus"],
                        ["env", "CORPUS_ARGS=\"--verbose --strict\""],
                        ["pre-start script", "  mkdir -p \"${LOG_DIR}\"   # create the log directory\n"
                                             "  chown corpus:corpus \"${LOG_DIR}\"\n"],
                        ["exec", "minijail0 -u corpus -g corpus /usr/bin/corpusd ${CORPUS_ARGS}"]]})

item("u02-upstart-override", "config/u02-cras.override", "upstart", [
    "an Upstart `.override` file: only the stanzas it replaces (`env`, `exec`)"],
    """# Override for the cras job: extra environment only
env CRAS_ARGS="--enable_hfp"
exec /usr/bin/cras ${CRAS_ARGS}
""",
    expect={"stanzas": [["env", "CRAS_ARGS=\"--enable_hfp\""], ["exec", "/usr/bin/cras ${CRAS_ARGS}"]]})

item("p01-seccomp-policy", "config/p01-corpusd-seccomp-x86_64.policy", "seccomp-policy", [
    "a minijail seccomp policy (ChromiumOS): `@include` and `@frequency` directives; `syscall: 1`; argument "
    "expressions with `==`, `in ~MASK`, `||` and `&&`; `return ERRNO` as a rule and as the action when a filter "
    "fails (`filter; return EPERM`)"],
    """# minijail seccomp policy for corpusd (x86_64)
@include /usr/share/policy/corpus-base.policy
read: 1
write: 1
openat: 1
mmap: arg2 in ~PROT_EXEC || arg2 in ~PROT_WRITE
mprotect: arg2 in ~PROT_EXEC
ioctl: arg1 == TCGETS || arg1 == FIONREAD
prctl: arg0 == PR_SET_NAME; return EPERM
socket: arg0 == AF_UNIX && arg1 == SOCK_STREAM
kill: return EPERM
exit_group: 1
@frequency ./corpusd.frequency
""",
    expect={"includes": ["/usr/share/policy/corpus-base.policy"], "frequency": ["./corpusd.frequency"],
            "rules": [["read", "1", None], ["write", "1", None], ["openat", "1", None],
                      ["mmap", "arg2 in ~PROT_EXEC || arg2 in ~PROT_WRITE", None],
                      ["mprotect", "arg2 in ~PROT_EXEC", None], ["ioctl", "arg1 == TCGETS || arg1 == FIONREAD", None],
                      ["prctl", "arg0 == PR_SET_NAME", "EPERM"], ["socket", "arg0 == AF_UNIX && arg1 == SOCK_STREAM", None],
                      ["kill", "return EPERM", None], ["exit_group", "1", None]],
            "note": "each rule is [syscall, filter, errno returned when the filter does not match or null]"})

item("alsa01-ucm2-card", "config/ucm2/corpus-card/corpus-card.conf", "alsa-conf", [
    "an ALSA UCM2 card file: `Syntax 6`; `=` and `;` as optional separators; `SectionUseCase.\"HiFi\"` (a dotted "
    "id with a quoted part); `Define.SpeakerPCM` with a `${CardId}` substitution left for alsa-lib"],
    """Syntax 6

Comment = "Corpus sound card";

SectionUseCase."HiFi" {
\tFile "HiFi.conf"
\tComment "Play HiFi quality music"
}

Define.SpeakerPCM "hw:${CardId},0"
""",
    expect={"tree": {"Syntax": 6, "Comment": "Corpus sound card",
                     "SectionUseCase": {"HiFi": {"File": "HiFi.conf", "Comment": "Play HiFi quality music"}},
                     "Define": {"SpeakerPCM": "hw:${CardId},0"}}})

item("alsa02-ucm2-verb", "config/ucm2/corpus-card/HiFi.conf", "alsa-conf", [
    "a UCM2 verb file: arrays of `cset` pairs (an array holds every token as its own value), compounds, an "
    "`If` block with `Condition`/`True`, single-quoted strings, a dotted id with a value (`Value.PlaybackPriority`), "
    "tab indentation and comments"],
    """# HiFi verb for the corpus card
SectionVerb {
\tEnableSequence [
\t\tcset "name='Master Playback Switch' on"
\t\tcset "name='Master Playback Volume' 80%"
\t]
\tValue {
\t\tTQ "HiFi"
\t}
}

SectionDevice."Speaker" {
\tComment "Speaker"
\tValue {
\t\tPlaybackPriority 100
\t\tPlaybackPCM "${var:SpeakerPCM}"
\t}
\tEnableSequence [
\t\tcset "name='Speaker Switch' on"
\t]
}

If.headphone {
\tCondition {
\t\tType ControlExists
\t\tControl "name='Headphone Jack'"
\t}
\tTrue {
\t\tSectionDevice."Headphones" {
\t\t\tComment 'Headphones'
\t\t\tConflictingDevice [ "Speaker" ]
\t\t\tValue.PlaybackPriority 200
\t\t}
\t}
}
""",
    expect={"tree": {
        "SectionVerb": {"EnableSequence": ["cset", "name='Master Playback Switch' on", "cset",
                                           "name='Master Playback Volume' 80%"], "Value": {"TQ": "HiFi"}},
        "SectionDevice": {"Speaker": {"Comment": "Speaker",
                                      "Value": {"PlaybackPriority": 100, "PlaybackPCM": "${var:SpeakerPCM}"},
                                      "EnableSequence": ["cset", "name='Speaker Switch' on"]}},
        "If": {"headphone": {"Condition": {"Type": "ControlExists", "Control": "name='Headphone Jack'"},
                             "True": {"SectionDevice": {"Headphones": {
                                 "Comment": "Headphones", "ConflictingDevice": ["Speaker"],
                                 "Value": {"PlaybackPriority": 200}}}}}}}})

item("x01-xorg-conf", "config/x01-20-corpus.conf", "xorg-conf", [
    "an `xorg.conf.d` snippet: three `Section`/`EndSection` blocks, `Option` entries with two quoted arguments, "
    "unquoted and quoted values, a comment after an entry"],
    """# X.org configuration snippet
Section "Device"
    Identifier  "Corpus Graphics"
    Driver      "modesetting"
    Option      "TearFree" "true"
    Option      "DRI"      "3"
EndSection

Section "InputClass"
    Identifier "touchpad"
    MatchIsTouchpad "on"
    MatchDevicePath "/dev/input/event*"
    Driver "libinput"
    Option "Tapping" "on"   # comment after an entry
EndSection

Section "ServerFlags"
    Option "AutoAddGPU" "off"
EndSection
""",
    expect={"sections": [
        {"section": "Device", "entries": [["Identifier", "Corpus Graphics"], ["Driver", "modesetting"],
                                          ["Option", "TearFree", "true"], ["Option", "DRI", "3"]]},
        {"section": "InputClass", "entries": [["Identifier", "touchpad"], ["MatchIsTouchpad", "on"],
                                              ["MatchDevicePath", "/dev/input/event*"], ["Driver", "libinput"],
                                              ["Option", "Tapping", "on"]]},
        {"section": "ServerFlags", "entries": [["Option", "AutoAddGPU", "off"]]}]})

item("n01-nftables", "config/n01-firewall.nft", "nftables", [
    "an nftables ruleset as `nft -f` loads it: shebang, `flush ruleset`, `define` variables, an `inet` table with "
    "a named set and three base chains (type/hook/priority/policy on one line with `;`), anonymous sets, "
    "`ct state`, a comment after a rule, an `ip` nat table with `masquerade`"],
    """#!/usr/sbin/nft -f
# Host firewall (corpus)
flush ruleset

define ssh_port = 22
define lan = 192.168.0.0/16

table inet filter {
\tset allowed_tcp {
\t\ttype inet_service
\t\telements = { $ssh_port, 80, 443 }
\t}

\tchain input {
\t\ttype filter hook input priority filter; policy drop;
\t\tct state established,related accept
\t\tct state invalid drop
\t\tiif "lo" accept
\t\tip saddr $lan tcp dport @allowed_tcp accept
\t\tmeta l4proto { icmp, ipv6-icmp } accept   # ping
\t\tcounter comment "dropped by policy"
\t}

\tchain forward {
\t\ttype filter hook forward priority filter; policy drop;
\t}

\tchain output {
\t\ttype filter hook output priority filter; policy accept;
\t}
}

table ip nat {
\tchain postrouting {
\t\ttype nat hook postrouting priority srcnat; policy accept;
\t\toifname "eth0" masquerade
\t}
}
""",
    expect={"defines": {"ssh_port": "22", "lan": "192.168.0.0/16"},
            "tables": [{"family": "inet", "name": "filter", "sets": ["allowed_tcp"],
                        "chains": [{"name": "input", "type": "filter", "hook": "input", "priority": "filter",
                                    "policy": "drop", "rules": 6},
                                   {"name": "forward", "type": "filter", "hook": "forward", "priority": "filter",
                                    "policy": "drop", "rules": 0},
                                   {"name": "output", "type": "filter", "hook": "output", "priority": "filter",
                                    "policy": "accept", "rules": 0}]},
                       {"family": "ip", "name": "nat", "sets": [],
                        "chains": [{"name": "postrouting", "type": "nat", "hook": "postrouting", "priority": "srcnat",
                                    "policy": "accept", "rules": 1}]}]})

item("hd01-pages-headers", "config/hd01-_headers", "cf-headers", [
    "a Cloudflare Pages `_headers` file: URL patterns with a splat, a `:placeholder` and an absolute "
    "`https://:project.pages.dev/*` pattern; indented `Name: value` lines; a strict `'self'` CSP with `;` "
    "inside the value; `! Name` to detach a header set by an earlier rule; comments"],
    """# Cloudflare Pages _headers
/*
  X-Frame-Options: DENY
  X-Content-Type-Options: nosniff
  Referrer-Policy: no-referrer
  Content-Security-Policy: default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'self'
  Cross-Origin-Embedder-Policy: require-corp
  Cross-Origin-Opener-Policy: same-origin

/assets/*
  Cache-Control: public, max-age=31536000, immutable
  ! Referrer-Policy

/:lang/docs/*
  X-Robots-Tag: noindex

https://:project.pages.dev/*
  X-Robots-Tag: noindex
""",
    expect={"rules": [
        {"pattern": "/*", "set": [["X-Frame-Options", "DENY"], ["X-Content-Type-Options", "nosniff"],
                                  ["Referrer-Policy", "no-referrer"],
                                  ["Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                                                              "object-src 'none'; base-uri 'self'"],
                                  ["Cross-Origin-Embedder-Policy", "require-corp"],
                                  ["Cross-Origin-Opener-Policy", "same-origin"]], "detach": []},
        {"pattern": "/assets/*", "set": [["Cache-Control", "public, max-age=31536000, immutable"]],
         "detach": ["Referrer-Policy"]},
        {"pattern": "/:lang/docs/*", "set": [["X-Robots-Tag", "noindex"]], "detach": []},
        {"pattern": "https://:project.pages.dev/*", "set": [["X-Robots-Tag", "noindex"]], "detach": []}]})


# ================================================================ patches, packages, checksums

def git_blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


PATCH_BEFORE = {"README.txt": "Corpus patch example\nline two\nline three", "old_name.cfg": "key = 1\n",
                "remove_me.txt": "obsolete\n", "src/hello.py": "def hello():\n    return \"hello\"\n",
                "windows.bat": "@echo off\r\necho one\r\n"}
PATCH_AFTER = {"README.txt": "Corpus patch example\nline two\nline three\n", "new_name.cfg": "key = 1\n",
               "scripts/run.sh": "#!/bin/sh\necho run\n",
               "src/hello.py": "def hello(name=\"world\"):\n    return f\"hello {name}\"\n",
               "windows.bat": "@echo off\r\necho two\r\n"}


def short(path_map: Dict[str, str], name: str) -> str:
    return git_blob(path_map[name].encode())[:7]


PATCH = f"""From 0123456789abcdef0123456789abcdef01234567 Mon Sep 17 00:00:00 2001
From: =?UTF-8?q?Corpus=20Contribut=C3=A9ur?= <corpus@example.org>
Date: Thu, 10 Dec 2026 08:30:00 -0500
Subject: [PATCH] Rework hello, rename config, add run script
 with a folded subject line

Body text of the commit message.
---
 README.txt                   | 2 +-
 old_name.cfg => new_name.cfg | 0
 remove_me.txt                | 1 -
 scripts/run.sh               | 2 ++
 src/hello.py                 | 4 ++--
 windows.bat                  | 2 +-
 6 files changed, 6 insertions(+), 5 deletions(-)
 rename old_name.cfg => new_name.cfg (100%)
 delete mode 100644 remove_me.txt
 create mode 100755 scripts/run.sh

diff --git a/README.txt b/README.txt
index {short(PATCH_BEFORE, "README.txt")}..{short(PATCH_AFTER, "README.txt")} 100644
--- a/README.txt
+++ b/README.txt
@@ -1,3 +1,3 @@
 Corpus patch example
 line two
-line three
\\ No newline at end of file
+line three
diff --git a/old_name.cfg b/new_name.cfg
similarity index 100%
rename from old_name.cfg
rename to new_name.cfg
diff --git a/remove_me.txt b/remove_me.txt
deleted file mode 100644
index {short(PATCH_BEFORE, "remove_me.txt")}..0000000
--- a/remove_me.txt
+++ /dev/null
@@ -1 +0,0 @@
-obsolete
diff --git a/scripts/run.sh b/scripts/run.sh
new file mode 100755
index 0000000..{short(PATCH_AFTER, "scripts/run.sh")}
--- /dev/null
+++ b/scripts/run.sh
@@ -0,0 +1,2 @@
+#!/bin/sh
+echo run
diff --git a/src/hello.py b/src/hello.py
index {short(PATCH_BEFORE, "src/hello.py")}..{short(PATCH_AFTER, "src/hello.py")} 100644
--- a/src/hello.py
+++ b/src/hello.py
@@ -1,2 +1,2 @@
-def hello():
-    return "hello"
+def hello(name="world"):
+    return f"hello {{name}}"
diff --git a/windows.bat b/windows.bat
index {short(PATCH_BEFORE, "windows.bat")}..{short(PATCH_AFTER, "windows.bat")} 100644
--- a/windows.bat
+++ b/windows.bat
@@ -1,2 +1,2 @@
 @echo off\r
-echo one\r
+echo two\r
--\x20
2.47.0

"""

for name, data in PATCH_BEFORE.items():
    item(f"d01-before-{name.replace('/', '-').replace('.', '-')}", f"patch/before/{name}", "patch-tree",
         ["a file the patch applies to"], parts=[data], newline="raw")
for name, data in PATCH_AFTER.items():
    item(f"d01-after-{name.replace('/', '-').replace('.', '-')}", f"patch/after/{name}", "patch-tree",
         ["what the file must be after the patch"], parts=[data], newline="raw",
         mode=0o755 if name.endswith(".sh") else 0o644)
item("d01-format-patch", "patch/0001-rework-hello.patch", "patch", [
    "`git format-patch` output: an mbox `From ` line, an RFC 2047 encoded author, a subject folded over two lines, "
    "a diffstat, the `-- ` signature",
    "a modification, a pure rename (similarity 100%), a deletion, a new executable file, `\\ No newline at end of "
    "file` on the old side, a hunk with `+0,0` and one with `-0,0`, a file with CRLF lines (so the patch has "
    "mixed line ends)", "`index` lines carry the abbreviated SHA-1 blob ids of the files in `before/` and `after/`"],
    parts=[PATCH], newline="raw",
    expect={"author": "Corpus Contributéur <corpus@example.org>",
            "subject": "Rework hello, rename config, add run script with a folded subject line",
            "files": [{"status": "M", "old": "README.txt", "new": "README.txt"},
                      {"status": "R", "old": "old_name.cfg", "new": "new_name.cfg"},
                      {"status": "D", "old": "remove_me.txt", "new": None},
                      {"status": "A", "old": None, "new": "scripts/run.sh", "mode": "100755"},
                      {"status": "M", "old": "src/hello.py", "new": "src/hello.py"},
                      {"status": "M", "old": "windows.bat", "new": "windows.bat"}],
            "insertions": 6, "deletions": 5, "applies_to": "patch/before", "result": "patch/after"})

EBUILD = """# Copyright 2026 file-corpus
# Distributed under the terms of the MIT License

EAPI=8

PYTHON_COMPAT=( python3_{12..13} )
inherit python-single-r1 systemd

DESCRIPTION="Corpus tools: build and verify test fixtures"
HOMEPAGE="https://example.org/corpus-tools"
SRC_URI="https://example.org/releases/v${PV}.tar -> ${P}.tar
\tdoc? ( https://example.org/releases/${PN}-docs-${PV}.tar.xz )"

LICENSE="MIT"
SLOT="0"
KEYWORDS="~amd64 ~arm64 -x86"
IUSE="+seccomp doc test"
RESTRICT="!test? ( test )"
REQUIRED_USE="${PYTHON_REQUIRED_USE}"

RDEPEND="${PYTHON_DEPS}
\tseccomp? ( sys-libs/libseccomp )
\t|| ( app-arch/zstd app-arch/xz-utils )"
DEPEND="${RDEPEND}"

src_install() {
\tpython_doscript corpus-verify
\tnewinitd "${FILESDIR}"/corpusd.initd corpusd
\tinsinto /etc/corpus
\tnewins - corpus.conf <<-EOF
\t\tstrict = true
\tEOF
}
"""
item("eb01-ebuild", "gentoo/app-misc/corpus-tools/corpus-tools-1.2.3_rc1-r2.ebuild", "ebuild", [
    "a Gentoo ebuild (EAPI 8): the version in the file name (`_rc1` suffix, `-r2` revision); `PYTHON_COMPAT` "
    "with brace expansion; `inherit`; a multi-line `SRC_URI` with `->` renaming and a USE-conditional group; "
    "`KEYWORDS` with `~` and `-`; `IUSE` defaults (`+seccomp`); `|| ( )` any-of dependencies; a tab-stripped "
    "here-document in `src_install`"], EBUILD,
    expect={"category": "app-misc", "PN": "corpus-tools", "PV": "1.2.3_rc1", "PR": "r2", "PVR": "1.2.3_rc1-r2",
            "P": "corpus-tools-1.2.3_rc1", "version": {"numbers": [1, 2, 3], "letter": None,
                                                       "suffixes": [["rc", 1]], "revision": 2},
            "vars": {"EAPI": "8", "LICENSE": "MIT", "SLOT": "0", "KEYWORDS": ["~amd64", "~arm64", "-x86"],
                     "IUSE": [["seccomp", True], ["doc", False], ["test", False]],
                     "SRC_URI": ["https://example.org/releases/v1.2.3_rc1.tar", "->", "corpus-tools-1.2.3_rc1.tar",
                                 "doc?", "(", "https://example.org/releases/corpus-tools-docs-1.2.3_rc1.tar.xz", ")"]},
            "inherit": ["python-single-r1", "systemd"], "functions": ["src_install"],
            "distfiles_always": ["corpus-tools-1.2.3_rc1.tar"]})

item("eb02-distfile", "gentoo/distfiles/corpus-tools-1.2.3_rc1.tar", "tar-distfile", [
    "the distfile the ebuild fetches: a ustar archive written here (fixed owner and times), so its size and "
    "hashes in `Manifest` can be checked"],
    expect={"members": [["corpus-tools-1.2.3_rc1/", "dir"], ["corpus-tools-1.2.3_rc1/corpus-verify", "file"],
                        ["corpus-tools-1.2.3_rc1/README", "file"]]},
    tar_members=[{"name": "corpus-tools-1.2.3_rc1/", "type": "dir", "mode": 0o755},
                 {"name": "corpus-tools-1.2.3_rc1/corpus-verify", "type": "file", "mode": 0o755,
                  "data": "#!/usr/bin/env python3\nprint('ALL OK')\n"},
                 {"name": "corpus-tools-1.2.3_rc1/README", "type": "file", "mode": 0o644,
                  "data": "corpus-tools: build and verify test fixtures\n"}])

item("eb03-manifest", "gentoo/app-misc/corpus-tools/Manifest", "gentoo-manifest", [
    "a thin Gentoo `Manifest`: one `DIST` line with the size, BLAKE2B and SHA512 of the distfile above"],
    generated="manifest-dist", dist="gentoo/distfiles/corpus-tools-1.2.3_rc1.tar",
    expect={"entries": [["DIST", "corpus-tools-1.2.3_rc1.tar", "gentoo/distfiles/corpus-tools-1.2.3_rc1.tar"]]})

SUM_PAYLOAD = {"checksums/payload/alpha.txt": "alpha\n", "checksums/payload/name with spaces.txt": "spaces\n",
               "checksums/payload/binary.bin": "\x00\x01\x02\xff", "checksums/payload/tagged.txt": "tagged\n"}
for name, data in SUM_PAYLOAD.items():
    item(f"k00-{os.path.basename(name).replace(' ', '-').replace('.', '-')}", name, "sums-payload",
         ["a file listed in the checksum files"], parts=[data.encode("latin-1") if name.endswith(".bin") else data],
         newline="raw")
item("k01-sha512sums", "checksums/SHA512SUMS", "checksum-list", [
    "`sha512sum` output: text-mode (two spaces) and binary-mode (` *`) lines, a file name with spaces, and a "
    "BSD-style tagged line (`SHA512 (name) = ...`, as `sha512sum --tag` writes) in the same file"],
    generated="sums", algo="sha512",
    lines=[["text", "payload/alpha.txt"], ["binary", "payload/binary.bin"], ["text", "payload/name with spaces.txt"],
           ["tag", "payload/tagged.txt"]],
    expect={"entries": [["payload/alpha.txt", "text"], ["payload/binary.bin", "binary"],
                        ["payload/name with spaces.txt", "text"], ["payload/tagged.txt", "tag"]]})
item("k02-sha256sums-crlf", "checksums/SHA256SUMS-windows.txt", "checksum-list", [
    "the same list for SHA-256 written on Windows: CRLF line ends and upper-case hex digits"],
    generated="sums", algo="sha256", newline="CRLF", upper=True,
    lines=[["text", "payload/alpha.txt"], ["binary", "payload/binary.bin"], ["text", "payload/name with spaces.txt"]],
    expect={"entries": [["payload/alpha.txt", "text"], ["payload/binary.bin", "binary"],
                        ["payload/name with spaces.txt", "text"]]})


# ================================================================ scripts

PS1 = """#Requires -Version 5.1
param(
    [string]$Image = "disk.vhdx",
    [switch]$Strict
)
$ErrorActionPreference = 'Stop'
$dash = "—"
$name = 'Résumé'
$literal = @'
No $expansion here — single-quoted here-string
'@
$expanded = @"
Image: $Image `t tab
"@
Write-Host "$name $dash $literal"
"""
PS_EXPECT_UTF8 = {"lines": {"$dash": "$dash = \"—\"", "$name": "$name = 'Résumé'"}}
item("ps01-utf8-bom-crlf", "scripts/ps01-utf8-bom-crlf.ps1", "powershell", [
    "PowerShell with a UTF-8 BOM and CRLF: what Windows PowerShell 5.1 needs to read non-ASCII text correctly; "
    "`#Requires`, a `param()` block, single- and double-quoted here-strings, a backtick escape"],
    PS1, encoding="utf-8-sig", newline="CRLF",
    expect={"windows_powershell_5_1_reads_as": "utf-8", **PS_EXPECT_UTF8})
item("ps02-utf8-no-bom", "scripts/ps02-utf8-no-bom.ps1", "powershell", [
    "the same script in UTF-8 without a BOM and with LF: PowerShell 7 reads it as UTF-8, Windows PowerShell 5.1 "
    "reads it in the ANSI code page (windows-1252 on an English system), so `—` becomes `â€”` and `é` becomes `Ã©`"],
    PS1, encoding="utf-8", newline="LF",
    expect={"windows_powershell_5_1_reads_as": "windows-1252", **PS_EXPECT_UTF8,
            "windows_powershell_5_1_sees": {"$dash": "$dash = \"â€”\"", "$name": "$name = 'RÃ©sumÃ©'"}})
item("ps03-utf16le-bom", "scripts/ps03-utf16le-bom.ps1", "powershell", [
    "the same script in UTF-16LE with a BOM and CRLF, what Windows PowerShell 5.1's `Out-File` and `>` write by "
    "default; a reader that assumes UTF-8 sees NUL bytes between letters"],
    PS1, encoding="utf-16-le-bom", newline="CRLF",
    expect={"windows_powershell_5_1_reads_as": "utf-16-le", **PS_EXPECT_UTF8})

SH = """#!/usr/bin/env bash
# Bash edge cases
set -euo pipefail
readonly IMAGE="${1:-disk.img}"
declare -a parts=(STATE "KERN-A" 'ROOT A')
printf '%s\\n' "${parts[@]}"
tab=$'a\\tb'
cat <<'EOF'
literal $IMAGE
EOF
cat <<-EOF
\texpanded ${IMAGE}
\tEOF
if [[ -f "$IMAGE" ]]; then
  echo "found"
fi
"""
item("sh01-bash-lf", "scripts/sh01-bash-lf.sh", "shell", [
    "a Bash script: `env` shebang, `set -euo pipefail`, parameter defaults, arrays with mixed quoting, ANSI-C "
    "`$'...'` quoting, a quoted here-document (no expansion) and a `<<-` one with tab-stripped lines"],
    SH, mode=0o755, expect={"shebang": "/usr/bin/env bash", "heredocs": ["EOF", "EOF"]})
item("sh90-bash-crlf", "scripts/sh90-bash-crlf.sh", "shell", [
    "*invalid:* the same script with CRLF line ends, as a Windows checkout without `.gitattributes` makes it: "
    "Bash reads the carriage returns as part of each word"],
    SH, newline="CRLF", mode=0o755, valid=False,
    invalid_because="CRLF line ends: bash treats \\r as part of words, so `set -euo pipefail\\r` fails and "
                    "`then\\r` is not the keyword `then`",
    expect={"shebang": "/usr/bin/env bash\r"})


# ================================================================ logs

item("l01-serial-console", "logs/l01-serial-console.log", "serial-log", [
    "a serial console capture: NUL bytes before the first line, CRLF, ANSI colour escapes, a progress line "
    "rewritten with bare CRs, two bytes of line noise that are not UTF-8, no newline after the login prompt"],
    parts=[b"\x00\x00", "[    0.000000] Linux version 6.6.0-corpus (builder@corpus) #1 SMP PREEMPT\r\n"
           "[    0.004000] Command line: BOOT_IMAGE=/syslinux/vmlinuz.A root=/dev/dm-0 dm_verity.error_behavior=3\r\n"
           "\x1b[0;32m[  OK  ]\x1b[0m Started corpusd.\r\n"
           "Progress: 10%\rProgress: 50%\rProgress: 100%\r\n"
           "line noise: ", b"\xff\xfe", "\r\nlogin: "], newline="raw",
    expect={"lines": 6, "nul_bytes": 2, "ansi_sequences": 2, "bare_carriage_returns": 2, "invalid_utf8_bytes": 2,
            "final_newline": False,
            "rendered": ["[    0.000000] Linux version 6.6.0-corpus (builder@corpus) #1 SMP PREEMPT",
                         "[    0.004000] Command line: BOOT_IMAGE=/syslinux/vmlinuz.A root=/dev/dm-0 "
                         "dm_verity.error_behavior=3",
                         "[  OK  ] Started corpusd.", "Progress: 100%", "line noise: ��", "login: "],
            "note": "rendered: NULs dropped, ANSI escapes removed, each bare CR returns to the start of the line, "
                    "invalid bytes replaced by U+FFFD"})

item("l02-syslog", "logs/l02-syslog.log", "syslog", [
    "RFC 5424 lines: fractional-second and Z timestamps, structured data with several parameters and escaped "
    "`\\\"` and `\\]` in a value, a BOM before a UTF-8 MSG (as the RFC allows), NILVALUEs, a line that is all "
    "NILVALUEs with no MSG",
    "RFC 3164 (BSD) lines in the same file: `Mmm dd hh:mm:ss`, a space-padded day, a `tag:`"],
    parts=["<165>1 2026-12-10T08:30:00.003Z host.example.org corpusd 1234 ID47 "
           "[exampleSDID@32473 iut=\"3\" eventSource=\"Application\" eventID=\"1011\"]"
           "[meta@32473 note=\"a \\\"q\\\" \\] end\"] ", b"\xef\xbb\xbf", "An application event with a BOM\n"
           "<34>1 2026-12-10T08:30:01Z host.example.org su - ID48 - 'su root' failed for corpus on /dev/pts/8\n"
           "<13>1 - - - - - -\n"
           "<34>Dec 10 08:30:02 host su: 'su root' failed for corpus on /dev/pts/8\n"
           "<190>Dec  1 08:30:03 host kernel: [ 12.000000] padded day of month\n"], newline="raw",
    expect={"records": [
        {"format": "rfc5424", "facility": 20, "severity": 5, "version": 1, "timestamp": "2026-12-10T08:30:00.003Z",
         "hostname": "host.example.org", "app": "corpusd", "procid": "1234", "msgid": "ID47",
         "sd": [["exampleSDID@32473", [["iut", "3"], ["eventSource", "Application"], ["eventID", "1011"]]],
                ["meta@32473", [["note", "a \"q\" ] end"]]]],
         "msg": "An application event with a BOM", "msg_bom": True},
        {"format": "rfc5424", "facility": 4, "severity": 2, "version": 1, "timestamp": "2026-12-10T08:30:01Z",
         "hostname": "host.example.org", "app": "su", "procid": None, "msgid": "ID48", "sd": [],
         "msg": "'su root' failed for corpus on /dev/pts/8", "msg_bom": False},
        {"format": "rfc5424", "facility": 1, "severity": 5, "version": 1, "timestamp": None, "hostname": None,
         "app": None, "procid": None, "msgid": None, "sd": [], "msg": None, "msg_bom": False},
        {"format": "rfc3164", "facility": 4, "severity": 2, "timestamp": "Dec 10 08:30:02", "hostname": "host",
         "tag": "su", "msg": "'su root' failed for corpus on /dev/pts/8"},
        {"format": "rfc3164", "facility": 23, "severity": 6, "timestamp": "Dec  1 08:30:03", "hostname": "host",
         "tag": "kernel", "msg": "[ 12.000000] padded day of month"}]})


def main() -> None:
    ids = [it["id"] for it in ITEMS]
    assert len(ids) == len(set(ids)), "duplicate ids"
    spec = {"corpus": "config-edge", "items": ITEMS}
    with open(os.path.join(HERE, "spec.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(spec, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"wrote {len(ITEMS)} items to source/spec.json")


if __name__ == "__main__":
    main()
