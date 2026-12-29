#!/usr/bin/env python3
"""
crosscheck_tools.py: read the config-edge files with reference tools, when they are installed, and
compare what they find with manifest.json. Optional: not run in CI. Prints one line per check:
OK, DIFF (the tool disagrees; the line says how), or SKIP (tool missing).

Tools used: pandoc (Markdown, reST, man, DocBook, HTML outlines), PyYAML (YAML 1.1), python-dotenv,
git apply and GNU patch (the patch), sha512sum/sha256sum (the checksum lists), nft -c (the ruleset),
xmllint (DocBook), bash -n (the shell scripts), tar (the distfile), git mailinfo (patch headers).

Usage:  python3 crosscheck_tools.py
"""

from __future__ import annotations

import datetime
import io
import json
import math
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any, Dict, List

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")
with open(os.path.join(ROOT, "manifest.json"), encoding="utf-8") as _mf:
    M = json.load(_mf)
BY = {it["id"]: it for it in M["items"]}
results: List[str] = []


def report(status: str, what: str, detail: str = "") -> None:
    line = f"{status:<5} {what}" + (f": {detail}" if detail else "")
    results.append(line)
    print(line)


def path(iid: str) -> str:
    return os.path.join(OUT, BY[iid]["file"])


def run(cmd: List[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, **kw)


# ---------------------------------------------------------------- pandoc outlines

def stringify(inl: List) -> str:
    out = []
    for x in inl:
        t, c = x["t"], x.get("c")
        if t == "Str":
            out.append(c)
        elif t in ("Space", "SoftBreak", "LineBreak"):
            out.append(" ")
        elif t in ("Emph", "Strong", "Underline", "Strikeout", "SmallCaps", "Superscript", "Subscript"):
            out.append(stringify(c))
        elif t in ("Span", "Link"):
            out.append(stringify(c[1]))
        elif t == "Code":
            out.append(c[1])
        elif t == "Quoted":
            q = "“”" if c[0]["t"] == "DoubleQuote" else "‘’"
            out.append(q[0] + stringify(c[1]) + q[1])
    return "".join(out)


def walk(node: Any, acc: Dict) -> None:
    if isinstance(node, dict):
        t, c = node.get("t"), node.get("c")
        if t == "Header":
            acc["headings"].append([c[0], stringify(c[2])])
        elif t == "CodeBlock":
            classes = [k for k in c[0][1] if k not in ("sourceCode", "numberLines")]
            acc["code"].append([classes[0] if classes else None, c[1]])
        elif t == "Link":
            acc["links"].append(c[2][0])
        for v in node.values():
            walk(v, acc)
    elif isinstance(node, list):
        for v in node:
            walk(v, acc)


def pandoc_outline(iid: str, fmt: str) -> None:
    if not shutil.which("pandoc"):
        return report("SKIP", f"{iid} pandoc", "pandoc not installed")
    r = run(["pandoc", "-f", fmt, "-t", "json", path(iid)])
    if r.returncode:
        return report("DIFF", f"{iid} pandoc -f {fmt}", "pandoc failed: " + r.stderr.decode(errors="replace").strip()[:160])
    doc = json.loads(r.stdout)
    acc = {"headings": [], "code": [], "links": []}
    walk(doc["blocks"], acc)
    meta = doc["meta"]
    title = stringify(meta["title"]["c"]) if meta.get("title", {}).get("t") == "MetaInlines" else None
    if title and meta.get("section", {}).get("t") == "MetaInlines":  # man pages: NAME(section)
        title += f"({stringify(meta['section']['c'])})"
    acc["title"] = title
    exp = BY[iid]["expect"]["outline"]
    diffs = [f"{k}: pandoc {acc[k]!r} vs manifest {exp[k]!r}" for k in ("title", "headings", "code", "links")
             if acc[k] != exp[k]]
    known = KNOWN.get((iid, "pandoc"))
    if diffs and known and {d.split(":")[0] for d in diffs} <= known[0]:
        return report("KNOWN", f"{iid} pandoc -f {fmt}", known[1])
    report("DIFF" if diffs else "OK", f"{iid} pandoc -f {fmt}", "; ".join(diffs))


# Places where a tool reads a file differently from the format's reference implementation, on purpose:
# reported as KNOWN, with the reason, instead of DIFF.
KNOWN = {
    ("r01-restructuredtext", "pandoc"): ({"title", "headings"},
        "pandoc 3 keeps the document title as a level-1 heading and shifts the sections down one level; "
        "docutils (the reference) promotes it to the title"),
    ("dbk01-docbook-refentry", "pandoc"): ({"title"},
        "pandoc's DocBook reader does not take a title from refmeta (refentrytitle + manvolnum)"),
}


# ---------------------------------------------------------------- data files

def tag(v: Any) -> Any:
    if isinstance(v, dict):
        return {("$true_key" if k is True else k): tag(x) for k, x in v.items()}
    if isinstance(v, list):
        return [tag(x) for x in v]
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return {"$float": "nan" if math.isnan(v) else "inf" if v > 0 else "-inf"}
    if isinstance(v, datetime.datetime):
        return {"$datetime": v.isoformat()} if v.tzinfo else {"$datetime_local": v.isoformat()}
    if isinstance(v, datetime.date):
        return {"$date": v.isoformat()}
    return v


def yaml_checks() -> None:
    try:
        import yaml  # type: ignore
    except ImportError:
        return report("SKIP", "YAML", "PyYAML not installed")
    for it in M["items"]:
        if it["kind"] != "yaml":
            continue
        with open(os.path.join(OUT, it["file"]), encoding="utf-8") as f:
            text = f.read()
        try:
            got = tag(list(yaml.safe_load_all(text)))
        except yaml.YAMLError as ex:
            ok = not it["valid"]
            report("OK" if ok else "DIFF", f"{it['id']} PyYAML", f"rejected ({type(ex).__name__})")
            continue
        if not it["valid"]:
            report("DIFF", f"{it['id']} PyYAML", "accepted an invalid file")
            continue
        exp = it["expect"]["yaml_1_1"]
        report("OK" if got == exp else "DIFF", f"{it['id']} PyYAML (YAML 1.1)", "" if got == exp else repr(got)[:300])


def dotenv_check() -> None:
    try:
        import dotenv  # type: ignore
    except ImportError:
        return report("SKIP", "dotenv", "python-dotenv not installed")
    with open(path("e01-dotenv"), encoding="utf-8") as f:
        text = f.read()
    exp = BY["e01-dotenv"]["expect"]
    got = dict(dotenv.dotenv_values(stream=io.StringIO(text), interpolate=False))
    report("OK" if got == exp["values"] else "DIFF", "e01-dotenv python-dotenv", "" if got == exp["values"] else repr(got))
    got = dict(dotenv.dotenv_values(stream=io.StringIO(text)))
    want = {**exp["values"], **exp["interpolated"]}
    report("OK" if got == want else "DIFF", "e01-dotenv python-dotenv (interpolate)", "" if got == want else repr(got))


# ---------------------------------------------------------------- command-line tools

def _rmtree_force(p: str) -> None:
    """Remove a directory tree including Windows read-only .git objects."""
    if not os.path.exists(p):
        return

    def _on_exc(func, target, _exc):
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        func(target)

    shutil.rmtree(p, onexc=_on_exc)


def _trees_diff(left: str, right: str) -> str:
    """Compare two directory trees in pure Python so Windows hosts without GNU diff still work."""
    def collect(base: str) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__")]
            for fn in filenames:
                if fn.endswith((".pyc", ".pyo")):
                    continue
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, base).replace("\\", "/")
                with open(full, "rb") as f:
                    out[rel] = f.read()
        return out

    a, b = collect(left), collect(right)
    if a.keys() != b.keys():
        return f"files differ: got {sorted(a)}, want {sorted(b)}"
    bad = [k for k in sorted(a) if a[k] != b[k]]
    return f"content mismatch in {bad}" if bad else ""


def _have_host_bash() -> bool:
    if not shutil.which("bash"):
        return False
    r = subprocess.run(["bash", "-c", 'test -f "$1"', "_", __file__], capture_output=True)
    return r.returncode == 0


def tool_checks() -> None:
    # the patch, with git apply and GNU patch
    exp = BY["d01-format-patch"]["expect"]
    patch = path("d01-format-patch")
    for name, cmd in (("git apply", ["git", "-c", "core.autocrlf=false", "apply", patch]), ("GNU patch", ["patch", "-p1", "-s", "-i", patch])):
        if not shutil.which(cmd[0]):
            report("SKIP", f"d01-format-patch {name}", f"{cmd[0]} not installed")
            continue
        with tempfile.TemporaryDirectory() as t:
            work = os.path.join(t, "w")
            shutil.copytree(
                os.path.join(OUT, exp["applies_to"]),
                work,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )
            if cmd[0] == "git":
                run(["git", "init", "-q"], cwd=work)
            r = run(cmd, cwd=work)
            _rmtree_force(os.path.join(work, ".git"))
            tree_err = _trees_diff(work, os.path.join(OUT, exp["result"])) if r.returncode == 0 else "patch failed"
            mode_ok = True if os.name == "nt" else bool(os.stat(os.path.join(work, "scripts/run.sh")).st_mode & 0o111) if r.returncode == 0 else False
            ok = r.returncode == 0 and not tree_err and mode_ok
            report("OK" if ok else "DIFF", f"d01-format-patch {name}",
                   "" if ok else (r.stderr.decode(errors="replace") + " " + tree_err).strip()[:200] + ("" if mode_ok else " (run.sh not executable)"))
    if shutil.which("git"):
        with tempfile.TemporaryDirectory() as t:
            with open(patch, "rb") as pf:
                r = run(["git", "mailinfo", os.path.join(t, "m"), os.path.join(t, "p")], stdin=pf)
            info = dict(line.split(": ", 1) for line in r.stdout.decode().splitlines() if ": " in line)
            got = (f"{info.get('Author')} <{info.get('Email')}>", info.get("Subject"))
            ok = got == (exp["author"], exp["subject"])
            report("OK" if ok else "DIFF", "d01-format-patch git mailinfo", "" if ok else repr(got))
    # checksum lists
    for iid, tool in (("k01-sha512sums", "sha512sum"), ("k02-sha256sums-crlf", "sha256sum")):
        if not shutil.which(tool):
            report("SKIP", f"{iid} {tool} -c", f"{tool} not installed")
            continue
        r = run([tool, "-c", os.path.basename(path(iid))], cwd=os.path.dirname(path(iid)))
        n = r.stdout.decode().count(": OK")
        ok = r.returncode == 0 and n == len(BY[iid]["expect"]["entries"])
        report("OK" if ok else "DIFF", f"{iid} {tool} -c", "" if ok else (r.stdout + r.stderr).decode()[:200])
    # nftables
    if shutil.which("nft"):
        r = run(["nft", "-c", "-f", path("n01-nftables")])
        report("OK" if r.returncode == 0 else "DIFF", "n01-nftables nft -c", r.stderr.decode().strip()[:200])
    else:
        report("SKIP", "n01-nftables nft -c", "nft not installed")
    # DocBook well-formedness
    if shutil.which("xmllint"):
        r = run(["xmllint", "--noout", path("dbk01-docbook-refentry")])
        report("OK" if r.returncode == 0 else "DIFF", "dbk01-docbook-refentry xmllint", r.stderr.decode().strip()[:200])
    # shell scripts
    if _have_host_bash():
        r = run(["bash", "-n", path("sh01-bash-lf")])
        report("OK" if r.returncode == 0 else "DIFF", "sh01-bash-lf bash -n", r.stderr.decode().strip()[:200])
        with tempfile.TemporaryDirectory() as t:
            r = run(["bash", path("sh90-bash-crlf"), os.path.join(t, "none.img")])
            report("OK" if r.returncode != 0 else "DIFF", "sh90-bash-crlf bash (must fail)",
                   r.stderr.decode(errors="replace").strip().splitlines()[0][:160] if r.stderr else "no error")
        r = run(["bash", "-n", path("eb01-ebuild")])
        report("OK" if r.returncode == 0 else "DIFF", "eb01-ebuild bash -n", r.stderr.decode().strip()[:200])
    else:
        report("SKIP", "bash checks", "host-path bash not installed")
    # the distfile
    if shutil.which("tar"):
        r = run(["tar", "-tvf", path("eb02-distfile")])
        names = [line.split()[-1] for line in r.stdout.decode().splitlines()]
        want = [m[0] for m in BY["eb02-distfile"]["expect"]["members"]]
        report("OK" if names == want else "DIFF", "eb02-distfile tar -t", "" if names == want else repr(names))


def main() -> int:
    for iid, fmt in (("m01-commonmark-gfm", "gfm+yaml_metadata_block"), ("m03-bom-crlf", "gfm"),
                     ("r01-restructuredtext", "rst"), ("man01-roff", "man"), ("dbk01-docbook-refentry", "docbook"),
                     ("h01-html5", "html"), ("h02-windows-1252", "html")):
        pandoc_outline(iid, fmt)
    yaml_checks()
    dotenv_check()
    tool_checks()
    count = {k: sum(1 for r in results if r.startswith(k)) for k in ("OK", "KNOWN", "DIFF", "SKIP")}
    print(f"{len(results)} checks: " + ", ".join(f"{v} {k}" for k, v in count.items()))
    return 1 if count["DIFF"] else 0


if __name__ == "__main__":
    sys.exit(main())
