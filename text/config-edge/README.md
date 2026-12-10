# Documentation, configuration, patches, scripts and logs: edge cases with known meaning

59 files in the text formats that a documentation pipeline and an OS build meet every day:
**documentation markup** (Markdown, MDX, reStructuredText, AsciiDoc, man pages, DocBook, HTML, RFC
text, ABNF), **configuration** (YAML, TOML, JSON, JSONC, INI, `.env`, os-release, lsb-release,
sysctl.d, Upstart jobs, minijail seccomp policies, ALSA UCM2, xorg.conf, nftables, Cloudflare Pages
`_headers`), a **`git format-patch`** with the trees it applies to, a **Gentoo ebuild** with its
`Manifest` and distfile, **checksum lists**, **PowerShell** and **Bash** scripts in the encodings
and line ends that break them, and **logs** (a serial console capture, RFC 5424 and RFC 3164
syslog). They were chosen from what [guap-ai](https://github.com/adpaolucci/guap-ai)'s reference-doc
pipeline turns into training and retrieval data, and from what a ChromiumOS-derived overlay such as
TitaniumOS's ships and checks (ebuilds, Upstart overrides, seccomp policies, UCM2, `os-release`,
`SHA512SUMS`, a strict `_headers` CSP, PowerShell 5.1 build scripts).

`manifest.json` records what every file *means*, written by hand before any reader saw it:

- **Markup:** the outline: `title`, `headings` (level, plain text), `code` (language, exact
  content) and `links` (targets in document order). Prose is not in the manifest; the SHA-256
  covers it.
- **Configuration:** the parsed value, in JSON. Types JSON lacks are tagged: `{"$date": ...}`,
  `{"$datetime": ...}` (with offset), `{"$datetime_local": ...}`, `{"$time": ...}`,
  `{"$float": "nan"|"inf"|"-inf"}`, and `"$true_key"` for the YAML 1.1 boolean key `true`. YAML
  files carry the value under both YAML 1.1 (`yaml_1_1`, what PyYAML and many older tools give)
  and the YAML 1.2 core schema (`yaml_1_2`).
- **Patch:** author and subject after RFC 2047 decoding and header unfolding, each file's status
  (M/R/D/A), lines added and removed, and which tree it turns into which.
- **Everything:** encoding, BOM, line ends (`LF`, `CRLF`, `mixed`), final newline, line count,
  and, for scripts, the executable bit.

Three files are **negative fixtures** (`"valid": false`): a YAML file indented with a tab, a TOML
file that defines a table twice, and a Bash script with CRLF line ends. A reader passes on these
by refusing them (or, for the script, by failing as Bash does); the manifest says why.

## Source and licence

- **Content:** synthetic, written for this corpus in `source/make_sources.py`. Hosts and
  addresses are `example.org`, `localhost` and private ranges. The one value that looks like a
  credential, `API_TOKEN` in the `.env` file, reads `changeme-not-a-real-secret`. Package,
  command and daemon names (`corpus-tools`, `corpusd`, `corpus-verify`) are made up.
- **Licence:** MIT, as the rest of this repository.

## What the files exercise

### Documentation markup (`markup/`)

| File | Covers |
| --- | --- |
| `m01-commonmark-gfm.md` | YAML front matter; ATX headings with closing `#`s; setext headings; `\#` and `#5` that are not headings; a `#` in inline code and in a fence; a tilde fence holding a backtick fence; an indented code block; inline, titled, reference and autolinks; a GFM table; an HTML block whose link is raw HTML |
| `m02-mdx.mdx` | ESM `import`/`export`, a JSX component around Markdown, a `{/* */}` comment |
| `m03-bom-crlf.md` | a UTF-8 BOM right before the first `#` (a reader that keeps it misses the heading), CRLF, accented text |
| `r01-restructuredtext.rst` | an overlined document title (promoted to the title, as docutils does); a field list; section levels set by the order adornment styles appear; named, anonymous and indirect links; `::` literal block, `code-block`, `note`; a comment whose second line looks like an underline |
| `a01-asciidoc.adoc` | `=` title, attributes, `==`/`===` sections; `==` inside a listing block and inside line and block comments; URL and `link:` macros; an `include::` that is not a link |
| `man01-corpus-verify.8` | man(7): `.TH`, `.SH`, `.SS "quoted"`, `.TP`, font escapes, `\-` and `\(em`, a `.nf` block, `.UR`/`.UE` |
| `dbk01-docbook-refentry.xml` | a DocBook 5 `refentry` (what many man pages are built from): namespaces, nested refsect1/refsect2, `xlink:href`, a character reference, CDATA in a programlisting |
| `h01-html5.html` | headings inside `<script>`, `<style>` and a comment that are not headings; unclosed `<p>`s; a heading over three lines; `&nbsp;` (stays U+00A0); `<pre><code class="language-sh">` with entities; an `<a>` without `href` |
| `h02-windows-1252.html` | windows-1252 declared only by `<meta http-equiv>`: curly quotes, `€`, `–`, `…`, Latin-1 letters (invalid as UTF-8) |
| `rfc01-rfc-text.txt` | RFC plain-text layout: header block, dot-leader table of contents, numbered sections, a form feed with a running footer and header that split a sentence |
| `abnf01-grammar.abnf` | RFC 5234 ABNF with CRLF line ends, `=/`, comments, a continued rule, `%s"..."` (RFC 7405), `%x41-5A`, `%d13.10`, core rules used undefined |

### Configuration (`config/`)

| File | Covers |
| --- | --- |
| `y01-github-workflow.yml` | the `on:` key (the boolean `true` in YAML 1.1); `python-version: [3.10, "3.12", 3.13]` (3.10 is the float 3.1 everywhere); `ON: yes` (`{true: true}` in 1.1); `${{ }}`; a `run: \|` block |
| `y02-scalars-1-1-vs-1-2.yaml` | `NO`, `yes`, `off`, `0755`, `0o755`, `010`, `1:30`, `2026-12-10`, `1.10`, `.inf`, `.NaN`, `~`, empty, `0x1F`, `"010"`: what each is in YAML 1.1 and in YAML 1.2 |
| `y03-anchors-multidoc.yaml` | anchors, aliases, `<<` merge with an override; `\|-`, `>`, `\|+`; quoted escapes; a folded plain scalar; two documents split by `...` and `---` |
| `y90-tab-indent.yaml` | *invalid:* a tab in the indentation |
| `t01-pyproject.toml` | TOML 1.0: quoted, empty, literal and dotted keys; line-ending backslashes; literal strings; hex/octal/binary with `_`; the largest int64; `inf`/`nan`; offset, local date-time, date and time; arrays of tables; non-ASCII keys |
| `t90-table-twice.toml` | *invalid:* `[server]` defined twice |
| `c01-tsconfig.jsonc` | line, block and in-array comments; trailing commas; `//` and `/*` inside strings |
| `c02-chromium-policy.json` | a Chromium managed-policy file with a nested `ExtensionSettings` and `\u` escapes |
| `i01-settings.ini` | configparser: `[DEFAULT]` inheritance, `=` and `:`, lower-cased keys, an inline `;` kept in the value, continuation lines, an empty value, `%(name)s` raw and interpolated |
| `e01-dotenv.env` | python-dotenv: `export`, unquoted values with a trailing comment, `#` inside a value, single quotes, double-quoted escapes, `=` in a value, a two-line value, `${VAR}` with and without interpolation |
| `o01-os-release` | os-release(5) quoting: `\"`, `\$`, `\\`, single quotes, `ID_LIKE` |
| `o02-lsb-release` | ChromiumOS `/etc/lsb-release`: unquoted values with spaces and parentheses that `source` would choke on |
| `s01-99-hardening.conf` | sysctl.d: `#`/`;` comments, `/` separators, `-` prefix, a `*` glob, a value with inner spaces, trailing spaces |
| `u01-corpusd.conf`, `u02-cras.override` | Upstart: `start on` continued inside parentheses, `oom score`, `respawn limit`, quoted `env`, a `pre-start script` block, an `exec` continued with `\`; an `.override` file |
| `p01-corpusd-seccomp-x86_64.policy` | minijail: `@include`, `@frequency`, `==`, `in ~MASK`, `\|\|`, `&&`, `return ERRNO`, `filter; return EPERM` |
| `ucm2/corpus-card/*.conf` | ALSA UCM2: `Syntax 6`, optional `=` and `;`, `SectionUseCase."HiFi"`, `Define`, `cset` sequences (an array holds every token), `If`/`Condition`/`True`, single-quoted strings |
| `x01-20-corpus.conf` | an `xorg.conf.d` snippet: three sections, two-argument `Option`s, a trailing comment |
| `n01-firewall.nft` | nftables: `flush ruleset`, `define`, an `inet` table with a named set and three base chains, anonymous sets, a nat table |
| `hd01-_headers` | Cloudflare Pages `_headers`: splat, `:placeholder` and absolute patterns, a strict `'self'` CSP with `;` in the value, `! Name` detach |

### Patches, packages and checksums

| File | Covers |
| --- | --- |
| `patch/0001-rework-hello.patch` | `git format-patch`: mbox `From ` line, RFC 2047 author, folded subject, diffstat, `-- ` signature; a modification, a 100% rename, a deletion, a new executable file; `\ No newline at end of file`; `-0,0` and `+0,0` hunks; CRLF content lines (mixed line ends); `index` lines with the files' abbreviated SHA-1 blob ids |
| `patch/before/`, `patch/after/` | the trees the patch turns one into the other |
| `gentoo/app-misc/corpus-tools/corpus-tools-1.2.3_rc1-r2.ebuild` | EAPI 8: version with `_rc1` and `-r2`, `PYTHON_COMPAT` brace expansion, `inherit`, multi-line `SRC_URI` with `->` and a USE-conditional group, `~`/`-` keywords, `+` IUSE defaults, `\|\| ( )`, a `<<-` here-document |
| `gentoo/app-misc/corpus-tools/Manifest`, `gentoo/distfiles/*.tar` | a thin Manifest whose `DIST` line (size, BLAKE2B, SHA512) matches the ustar distfile next to it |
| `checksums/SHA512SUMS` | text-mode, binary-mode (`*`) and BSD-tagged (`SHA512 (name) = ...`) lines in one file; a name with spaces |
| `checksums/SHA256SUMS-windows.txt` | CRLF line ends and upper-case hex, as written on Windows |

### Scripts (`scripts/`) and logs (`logs/`)

| File | Covers |
| --- | --- |
| `ps01-utf8-bom-crlf.ps1` | UTF-8 with BOM and CRLF: what Windows PowerShell 5.1 needs to read `—` and `é` correctly; `param()`, both here-string kinds, a backtick escape |
| `ps02-utf8-no-bom.ps1` | the same without a BOM: PowerShell 7 reads UTF-8, Windows PowerShell 5.1 reads windows-1252 and sees `â€”` and `RÃ©sumÃ©` (the manifest gives both readings) |
| `ps03-utf16le-bom.ps1` | UTF-16LE with BOM, what 5.1's `Out-File` and `>` write |
| `sh01-bash-lf.sh` | `env` shebang, `set -euo pipefail`, arrays, `$'...'`, quoted and `<<-` here-documents; executable |
| `sh90-bash-crlf.sh` | *invalid:* the same with CRLF; Bash stops at `set: pipefail\r: invalid option name` |
| `l01-serial-console.log` | NULs, CRLF, ANSI colours, a progress line rewritten with bare CRs, two bytes of line noise that are not UTF-8, no final newline; the manifest gives the rendered lines |
| `l02-syslog.log` | RFC 5424 with structured data (escaped `\"` and `\]`), a BOM before the MSG, NILVALUEs, an all-NIL line; RFC 3164 lines with a space-padded day |

**Not covered yet:** YAML 1.2-only syntax that PyYAML rejects, complex keys and tags; TOML 1.1;
JSON5; Org mode, Textile, LaTeX; `.desktop` files and systemd units; Portage `package.use`,
`make.conf` and eclasses; `.reg` files and Windows `.inf`; sudoers, PAM and SELinux policy sources;
quilt series and `git am` mailboxes with several patches; signed checksum files (`.asc`, minisign);
journald binary logs and Windows `.evtx`. Additions are welcome: append a case to
`source/make_sources.py`.

## Files

- `manifest.json`: counts per kind, then one entry per file: `id`, `kind`, `file`, `covers`,
  `valid` (and `invalid_because`), `bytes`, `sha256`, `text` (encoding, BOM, line ends, final
  newline, lines), `mode` where it matters, and `expect`.
- `source/make_sources.py`: the files and their meaning as Python data; writes `source/spec.json`.
  To add a case, append it there and run
  `python3 source/make_sources.py && python3 build_corpus.py && python3 verify_corpus.py`.
- `build_corpus.py`: rebuilds `formats/` and `manifest.json` (Python 3.12+, standard library only).
  Byte-identical on every platform and Python version.
- `verify_corpus.py`: reads every file back with its own readers and checks it against the
  manifest: outline extractors for each markup language, an ABNF reader, a JSONC stripper, a YAML
  reader that resolves scalars under both schemas, readers for every configuration format above,
  a unified-diff reader that applies the patch to `before/` and compares with `after/` (and checks
  the `index` blob ids and the diffstat), ebuild file-name and variable parsing, the checksum lists
  and Manifest against the files they name, and log parsing and rendering. Where the standard
  library is the reference reader (json, tomllib, configparser, html.parser, xml.etree,
  email.header, tarfile) it is used. Prints `ALL OK`.
- `crosscheck_tools.py`: optional, not in CI. Compares the manifest with pandoc, PyYAML,
  python-dotenv, git apply, GNU patch, git mailinfo, sha512sum/sha256sum, nft, xmllint, bash and
  tar when they are installed. Differences that are a tool's known behaviour are reported as
  KNOWN with the reason.

## How it was generated

1. Wrote the files and what each means as data in `source/make_sources.py`.
2. Ran the reference tools before writing the verifier (December 2026; pandoc 3.1.3, PyYAML 6.0.3,
   python-dotenv 1.2.3, git 2.43, GNU patch 2.7.6, coreutils 9.4, nftables 1.0.9, libxml2 2.9.14,
   bash 5.2.21). All agreed with the
   manifest except where noted below, after one fix to the manifest: YAML 1.1 reads the *key* `ON`
   as the boolean true too, so `env: {ON: yes}` is `{true: true}`.
3. Wrote the verifier and changed bytes at random in every file, with the manifest hash bypassed so
   only the readers could notice. Every change in a patch tree, checksum payload or the distfile is
   caught by the file that describes it; changes to structure (a fence, an adornment, a quote, a
   brace, a key) are caught; changes inside prose and comments are not, since the manifest only
   records outlines for prose.
4. Built with Python 3.12 and 3.13 and compared hashes: identical.

## Reader behaviour it shows

- **YAML 1.1 vs 1.2:** `y01` and `y02` read differently under PyYAML (1.1) and a YAML 1.2 core
  schema reader. GitHub Actions itself treats `on:` as the string; a Python tool that loads a
  workflow with PyYAML gets the key `True`.
- **pandoc and reStructuredText:** pandoc 3.1.3 keeps the overlined document title of `r01` as a
  level-1 heading and shifts the sections down one level; docutils promotes it to the document
  title (its `doctitle_xform` default), which is what the manifest records.
- **pandoc and DocBook refentry:** pandoc reads `dbk01`'s sections, code and links but takes no
  title from `refmeta`.
- **pandoc and windows-1252:** pandoc honours `h02`'s `<meta http-equiv>` charset.
- **coreutils:** `sha256sum -c` (9.4) accepts the CRLF, upper-case `SHA256SUMS-windows.txt`, and
  `sha512sum -c` accepts tagged and untagged lines in one file.
- **Bash and CRLF:** run, `sh90` stops at line 3 with `set: pipefail\r: invalid option name`;
  `bash -n` reports `syntax error: unexpected end of file`, because `then\r` is not the keyword
  `then`, so the `if` is never closed.
- **Windows PowerShell 5.1** reads a BOM-less UTF-8 script in the ANSI code page; `ps02` records
  exactly what it then sees.
