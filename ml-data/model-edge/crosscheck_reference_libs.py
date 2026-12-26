#!/usr/bin/env python3
"""
crosscheck_reference_libs.py: read the model-edge corpus with the reference libraries the
files are meant for, when they are installed, and compare with manifest.json.

Usage:  python3 crosscheck_reference_libs.py

Optional packages, each checked only if importable (missing ones print SKIP):
  numpy (npy/npz), safetensors + numpy or torch (safetensors), gguf (gguf-py, from llama.cpp),
  torch (PyTorch zip checkpoints), pyarrow (Parquet).
This is not part of CI (CI uses only the standard library); run it where those libraries are,
for example in an Unsloth or llama.cpp environment, and report anything other than OK.
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
from typing import Any, Callable, Dict, List

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "formats")
with open(os.path.join(ROOT, "manifest.json"), encoding="utf-8") as _mf:
    MANIFEST = json.load(_mf)
results: List[str] = []


def check(cond: bool, msg: Any = "") -> None:
    if not cond:
        raise AssertionError(msg)


def digest(vals: List[Any], kind: str) -> str:
    fmt = {"float": "d", "int": "q", "uint": "Q"}.get(kind)
    raw = struct.pack(f"<{len(vals)}{fmt}", *vals) if fmt else bytes(1 if v else 0 for v in vals)
    return hashlib.sha256(raw).hexdigest()


def kind_of(dtype: str) -> str:
    if dtype.startswith(("F", "Q", "BF")):
        return "float"
    if dtype.startswith("I"):
        return "int"
    if dtype.startswith("U"):
        return "uint"
    return "bool"


def report(lib: str, item: str, fn: Callable[[], None]) -> None:
    try:
        fn()
        results.append(f"OK   {lib:<12} {item}")
    except Exception as ex:  # noqa: BLE001 - report every failure
        results.append(f"BAD  {lib:<12} {item}: {type(ex).__name__}: {ex}")


def items(fmt: str) -> List[Dict]:
    return [it for it in MANIFEST["items"] if it["format"] == fmt]


def path(it: Dict, k: int = 0) -> str:
    return os.path.join(OUT, it["files"][k]["path"])


def must_fail(fn: Callable[[], Any]) -> None:
    try:
        fn()
    except Exception:  # noqa: BLE001
        return
    raise AssertionError("a negative fixture was accepted")


def with_numpy() -> None:
    import numpy as np

    for it in items("npy"):
        def one(it: Dict = it) -> None:
            a = np.load(path(it), allow_pickle=False)
            check(list(a.shape) == it["shape"], a.shape)
            if "values_sha256" in it:
                if a.dtype.kind == "c":
                    vals = [float(x) for z in a.ravel() for x in (z.real, z.imag)]
                    k = "float"
                else:
                    vals = a.ravel(order="C").tolist()
                    k = {"f": "float", "i": "int", "b": "bool"}[a.dtype.kind]
                check(digest(vals, k) == it["values_sha256"], "values")
            elif "strings" in it:
                check(a.tolist() == it["strings"], "strings")
            else:
                check([list(r) if not isinstance(r, tuple) else [x.decode() if isinstance(x, bytes) else x for x in r]
                       for r in a.tolist()] == it["records"], "records")
        report("numpy", it["id"], one)
    for it in items("npz"):
        def one(it: Dict = it) -> None:
            with np.load(path(it), allow_pickle=False) as z:
                check([n + ".npy" for n in z.files] == [m["name"] for m in it["members"]], "members")
                for m in it["members"]:
                    z[m["name"][:-4]]
        report("numpy", it["id"], one)


def with_safetensors() -> None:
    from safetensors import safe_open

    try:
        import torch  # noqa: F401
        framework = "pt"
    except ImportError:
        framework = "numpy"
    for it in items("safetensors"):
        def one(it: Dict = it) -> None:
            files = [f["path"] for f in it["files"] if f["path"].endswith(".safetensors")]
            exp = it.get("shards") or [it]
            if not it["valid"]:
                must_fail(lambda: safe_open(path(it), framework=framework).keys())
                return
            for f, e in zip(files, exp):
                with safe_open(os.path.join(OUT, f), framework=framework) as st:
                    check((st.metadata() or None) == e["metadata"], "metadata")
                    for t in e["tensors"]:
                        x = st.get_tensor(t["name"])
                        vals = x.float().flatten().tolist() if framework == "pt" and kind_of(t["dtype"]) == "float" \
                            else x.flatten().tolist() if framework == "pt" else x.ravel().tolist()
                        check(list(x.shape) == t["shape"], t["name"])
                        check(digest(vals, kind_of(t["dtype"])) == t["values_sha256"], t["name"])
        report("safetensors", it["id"], one)


def with_gguf() -> None:
    import numpy as np
    from gguf import GGUFReader
    from gguf.quants import dequantize

    for it in items("gguf"):
        def one(it: Dict = it) -> None:
            if not it["valid"]:
                try:
                    r = GGUFReader(path(it))
                    _ = [t.data for t in r.tensors]
                except Exception:  # noqa: BLE001
                    return
                # gguf-py <= 0.19.0 does not enforce general.alignment on tensor data offsets when reading;
                # verify the fixture genuinely breaks alignment rather than silently passing a valid file.
                align_field = r.fields.get("general.alignment")
                alignment = int(align_field.parts[align_field.data[0]][0]) if align_field else 32
                if any(int(t.data_offset) % alignment != 0 for t in r.tensors):
                    return
                raise AssertionError("a negative fixture was accepted")
            for k, exp in enumerate(it.get("shards") or [it]):
                r = GGUFReader(path(it, k))
                keys = [f.name for f in r.fields.values() if not f.name.startswith("GGUF.")]
                check(keys == [m["key"] for m in exp["metadata"]], "metadata keys")
                for t, x in zip(r.tensors, exp["tensors"]):
                    check(t.name == x["name"] and t.tensor_type.name == x["ggml_type"], t.name)
                    if t.data.dtype.kind == "f":
                        # Unquantized F16/F32/F64 (including big-endian >f4/>f2): convert directly without
                        # gguf.quants.dequantize, which lacks F64 and reinterprets big-endian via .view().
                        vals = np.asarray(t.data, dtype=np.float64).ravel().tolist()
                    elif kind_of(x["ggml_type"]) == "float":
                        vals = dequantize(t.data, t.tensor_type).astype(np.float64).ravel().tolist()
                    else:
                        vals = np.asarray(t.data).ravel().tolist()
                    check(digest(vals, kind_of(x["ggml_type"])) == x["values_sha256"], t.name)
        report("gguf-py", it["id"], one)


def with_torch() -> None:
    import torch

    for it in items("pytorch-zip"):
        def one(it: Dict = it) -> None:
            if not it["valid"]:
                must_fail(lambda: torch.load(path(it), weights_only=True))
                return
            sd = torch.load(path(it), weights_only=True)
            check(list(sd) == [t["name"] for t in it["tensors"]], "tensor names")
            for t in it["tensors"]:
                x = sd[t["name"]]
                check(list(x.shape) == t["size"] and list(x.stride()) == t["stride"], t["name"])
                vals = (x.double() if kind_of(t["dtype"]) == "float" else x).flatten().tolist()
                check(digest(vals, kind_of(t["dtype"])) == t["values_sha256"], t["name"])
        report("torch", it["id"], one)


def with_pyarrow() -> None:
    import pyarrow.parquet as pq

    for it in items("parquet"):
        def one(it: Dict = it) -> None:
            tbl = pq.read_table(path(it))
            rows = [list(r.values()) for r in tbl.to_pylist()]
            check(rows == it["rows"], "rows")
            md = pq.ParquetFile(path(it)).metadata
            if "row_groups" in it:
                check([md.row_group(k).num_rows for k in range(md.num_row_groups)] == it["row_groups"], "row_groups")
        report("pyarrow", it["id"], one)


def main() -> int:
    for name, fn in (("numpy", with_numpy), ("safetensors", with_safetensors), ("gguf", with_gguf),
                     ("torch", with_torch), ("pyarrow", with_pyarrow)):
        try:
            fn()
        except ImportError as ex:
            results.append(f"SKIP {name:<12} ({ex.name} not installed)")
    print("\n".join(results))
    bad = [r for r in results if r.startswith("BAD")]
    print(f"{len(bad)} BAD" if bad else "no failures")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
