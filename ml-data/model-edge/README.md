# Model weights, datasets and indexes: edge cases with known content

53 items in 63 files covering the formats a local-model stack reads and writes: **GGUF** (10),
**safetensors** (6), **NumPy** `.npy`/`.npz` (15), **PyTorch** zip checkpoints (3), **Parquet** (5),
**SQLite** (6), **JSON Lines** (7) and a complete **Hugging Face model folder** (1). They were chosen
from what [guap-ai](https://github.com/adpaolucci/guap-ai) handles: QLoRA adapters exported to GGUF
and served by `llama-server`, ChatML SFT JSONL, a Parquet export for a dataset hub, an SQLite FTS5
RAG index and NumPy embedding caches.

`manifest.json` records what every file is meant to hold: GGUF metadata (key, value type, value)
and tensor infos (ggml type, `ne`, offset); safetensors headers; NumPy descr/shape/order; the
tensors of each PyTorch state dict with size, stride and storage offset; Parquet rows; SQLite
header fields and query results; JSONL records. Tensor contents are given as `values_sha256`: the
SHA-256 of the decoded values in storage order as little-endian float64 (float and quantised
types), int64, uint64 or uint8 (bool), plus the first few values. Every float recipe uses
multiples of 1/8 or 1/4 and every quantised block uses power-of-two scales, so the decoded values
are exact in every type they are stored in (F16, BF16, FP8, Q4_K...) and a reader either matches
the hash or is wrong.

Nine files are **negative fixtures** (`"valid": false`, ids `*9x-*`): a truncated GGUF, a GGUF
with a misaligned tensor offset, a safetensors file whose header length runs past the end, one
with overlapping `data_offsets`, a PyTorch checkpoint whose pickle calls `builtins.print`, and
JSON Lines with invalid records. A reader passes on these by refusing them, and the manifest
says why each is invalid.

## Source and licence

- **Content:** synthetic, written for this corpus in `source/make_sources.py`. Tensor values are
  formulas; texts are short made-up sentences. Model names such as `gemma-4-E4B-it` appear only
  as metadata strings; no weights come from any model.
- **Licence:** MIT, as the rest of this repository.

## What the files exercise

### GGUF (`gguf/`), written from ggml's `docs/gguf.md`

| File | Covers |
| --- | --- |
| `g01-all-value-types.gguf` | a metadata value of each of the 13 types; arrays of ints, floats, bools, strings; an empty array; an array of arrays; UTF-8 keys and values; an empty string; int64 beyond 2^53; F32, F16 and I32 tensors |
| `g02-tokenizer-chat-template.gguf` | `llama.*` hyperparameters; GPT-2 style BPE tokenizer (tokens with byte-level `Ġ`, CJK, emoji; token types; merges; BOS/EOS ids); a ChatML Jinja chat template; a BF16 tensor (ggml type 30) |
| `g03-quantized-blocks.gguf` | Q8_0, Q4_0 and Q4_K tensors (Q4_K: 144-byte super-blocks with 6-bit packed scales and mins, what `Q4_K_M` files mostly hold); tensor data in a different order from the tensor infos |
| `g04-custom-alignment.gguf` | `general.alignment = 64`; padding between tensors; I8, I16, I64, F64; a 4-D tensor |
| `g05-vocab-only.gguf` | no tensors (as `--vocab-only` writes); the file ends after the metadata |
| `g06-lora-adapter.gguf` | a LoRA adapter as `convert_lora_to_gguf.py` writes it: `general.type = adapter`, `adapter.type = lora`, `adapter.lora.alpha`, `lora_a`/`lora_b` tensors |
| `g07-big-endian.gguf` | big-endian GGUF (`--bigendian`): every number big-endian, the magic still `GGUF`; the version reads as `0x03000000` little-endian |
| `g08-split-0000{1,2}-of-00002.gguf` | a model split as `llama-gguf-split` writes it: `split.no`, `split.count`, `split.tensors.count` |
| `g90-truncated.gguf` | *invalid:* stops 100 bytes into the data section |
| `g91-misaligned-offset.gguf` | *invalid:* a tensor offset that is not a multiple of the alignment |

### safetensors (`safetensors/`)

| File | Covers |
| --- | --- |
| `s01-basic-dtypes.safetensors` | F32, F16, BF16, I64, BOOL, U8; `__metadata__`; header padded with spaces to a multiple of 8; header order of the reference writer (larger dtypes first, then by name) |
| `s02-edge-shapes-and-dtypes.safetensors` | a 0-d tensor (`shape: []`); zero-element tensors (`[0]`, `[3, 0]`, begin == end); F64, I8, I16, U16, I32, U32, U64, FP8 E4M3 and E5M2; a UTF-8 name with `/`; header keys in reverse data order; no `__metadata__`; extra header padding |
| `s03-sharded/` | two shards and `model.safetensors.index.json` (`metadata.total_size`, `weight_map`) as `save_pretrained` writes them |
| `s04-peft-lora-adapter/` | `adapter_model.safetensors` with PEFT `base_model.model.*.lora_A/lora_B` names and `adapter_config.json` |
| `s90-header-too-long.safetensors` | *invalid:* header length 1,000,000 in an 80-byte file |
| `s91-overlapping-offsets.safetensors` | *invalid:* two tensors' `data_offsets` overlap |

### NumPy (`numpy/`), NEP 1

`n01`–`n13`: format 1.0, 2.0 (4-byte header length) and 3.0 (UTF-8 header); `<f4`, `>i4`
(big-endian), `<f8` with `fortran_order: True`, a 0-d array, a `(0, 3)` array with no data, `|b1`,
`<U6` (UCS-4, an astral character), a structured dtype with an `S4` field, a non-ASCII field name,
`<c8`, `<f2`, and an `(8, 384)` float32 embedding cache. `z01-npz-stored.npz` and
`z02-npz-compressed.npz` hold copies of some of them as `np.savez`/`np.savez_compressed` write
them, with Zip64 extra fields in every local header (`force_zip64`).

### PyTorch (`pytorch/`)

| File | Covers |
| --- | --- |
| `p01-state-dict.pt` | the `torch.save` zip layout: `<stem>/data.pkl` (pickle protocol 2), `data/<key>` storages, `byteorder`, `version`, `.data/serialization_id`; stored members aligned to 64 bytes with `FB` padding extra fields; an `OrderedDict` of `_rebuild_tensor_v2` calls with persistent storage ids; F32, F16 and a 0-d I64 tensor |
| `p02-shared-storage-views.bin` | `pytorch_model.bin` naming; three tensors sharing one BF16 storage: the whole, a transposed view (stride `[1, 6]`) and a slice at storage offset 12 |
| `p90-unsafe-global.pt` | *invalid:* the pickle calls `builtins.print` (harmless: it prints one line). `torch.load(weights_only=True)` and any allow-list unpickler must refuse it; a plain `pickle.load` would run it |

### Parquet (`parquet/`), parquet-format Thrift definitions

All five hold the same ten-row table (`id` INT64, `domain` and `title` STRING, `approx_tokens`
INT32, nullable `score` DOUBLE, `in_force` BOOLEAN) except `q05`.

| File | Covers |
| --- | --- |
| `q01-plain-uncompressed.parquet` | PLAIN encoding, data page v1, no compression; RLE definition levels for the nulls; an empty string |
| `q02-snappy-dictionary.parquet` | Snappy (literals and copies); a dictionary page and RLE_DICTIONARY indices in a bit-packed run; min/max/null-count statistics |
| `q03-gzip-v2-pages.parquet` | GZIP; DATA_PAGE_V2 (levels uncompressed ahead of the compressed values, `num_nulls`, `num_rows`); a CRC32 in every page header |
| `q04-zstd-row-groups.parquet` | Zstandard; three row groups (4, 4, 2 rows); key-value metadata like a Hugging Face export |
| `q05-nested-list.parquet` | a LIST column (3-level `list`/`element` layout): repetition and definition levels for a null list, an empty list and a list with a null element |

### SQLite (`sqlite/`)

| File | Covers |
| --- | --- |
| `d01-schema-objects.sqlite` | INTEGER/REAL/TEXT/BLOB/NULL; rowid, WITHOUT ROWID and STRICT tables; an index, a view, a trigger, a generated column; the largest rowid; `user_version` and `application_id` |
| `d02-fts5-rag-index.sqlite` | guap-ai's RAG index schema: `chunks`, an external-content FTS5 table (`porter unicode61`) with its shadow tables, `lineages` |
| `d03-utf16le.sqlite` | text encoding UTF-16le |
| `d04-overflow-small-pages.sqlite` | 512-byte pages; a 20,000-byte BLOB and 5,000-character TEXT on overflow chains; interior B-tree pages |
| `d05-freelist-autovacuum.sqlite` | `auto_vacuum = INCREMENTAL` (pointer-map pages); deleted rows on the freelist |
| `d06-json-jsonb.sqlite` | the same JSON as TEXT and as SQLite's binary JSONB |

### JSON Lines (`jsonl/`)

| File | Covers |
| --- | --- |
| `j01-chatml-sft.jsonl` | ChatML SFT records (`messages` with system/user/assistant, `meta`) as guap-ai's `build_dataset.py` writes them |
| `j02-bom-crlf-blank.jsonl` | a UTF-8 BOM; CRLF; blank and whitespace-only lines; no final newline |
| `j03-unicode-escapes.jsonl` | each text raw and `\u`-escaped (surrogate pairs); raw U+2028/U+2029 inside strings, which `str.splitlines()` and JavaScript treat as line ends; NFC vs NFD; `\u0000`; right-to-left text |
| `j04-numbers-and-keys.jsonl` | 2^53 + 1 and 2^64; `-0`, `1E400` (overflows a double), `5e-324`; `1.0` vs `1`; a duplicate key; 64 levels of nesting |
| `j05-long-record.jsonl` | a 299,000-byte record between two short ones |
| `j06-chatml-sft.jsonl.gz`, `.zst` | j01 compressed |
| `j90-invalid-lines.jsonl` | *invalid* lines 2-7: trailing comma, single quotes, `NaN`, a lone surrogate escape, a raw 0xFF byte, a cut-off record; lines 1 and 8 are valid |

### Hugging Face model folder (`hf-model/h01-tiny-llama/`)

`config.json`, `generation_config.json` (two EOS ids), `tokenizer.json` (byte-level BPE with
merges and added tokens), `tokenizer_config.json` (chat template, `added_tokens_decoder`),
`special_tokens_map.json` and a BF16 `model.safetensors` whose embedding rows match the vocabulary.

**Not covered yet:** GGUF tensors in the other k-quants (Q2_K, Q3_K, Q5_K, Q6_K) and i-quants;
safetensors bigger than 4 GiB; the legacy (pre-1.6) PyTorch tar/pickle format; ONNX; TFLite; Arrow
IPC/Feather; Parquet with DELTA encodings, page indexes or bloom filters; SQLite in WAL mode with a
`-wal` file (its header salts are random, so it can't be rebuilt byte for byte); Lance; HDF5.
Additions are welcome: append a case to `source/make_sources.py`.

## Formats

| Path in `formats/` | Format | How it was produced | Independent of the library under test |
| --- | --- | --- | --- |
| `gguf/` | GGUF v3 | `build_corpus.py`, from `docs/gguf.md`; quantised blocks from the `block_q*` layouts in ggml | **spec-built** |
| `safetensors/` | safetensors | `build_corpus.py`, from the format description | **spec-built** |
| `numpy/` | NPY 1.0/2.0/3.0, NPZ | `build_corpus.py`, from NEP 1; zip and deflate written here | **spec-built** |
| `pytorch/` | PyTorch zip checkpoint | `build_corpus.py`: the layout of `torch/serialization.py`, pickle opcodes written one by one | **spec-built** (layout of torch 2.x; not written by torch) |
| `parquet/` | Apache Parquet | `build_corpus.py`: Thrift compact protocol, encodings, Snappy, gzip and Zstandard (raw blocks) written here | **spec-built** |
| `sqlite/` | SQLite 3 database | the `sqlite3` module; header bytes 96-99 (version of the last writer) set to 3045000 | written by SQLite itself (the only reference writer) |
| `jsonl/`, `hf-model/` | JSON Lines, JSON | `json` module and byte strings; gzip and Zstandard written here | yes |

Spec-built files are not what the reference tools write byte for byte (gguf-py, `torch.save`,
pyarrow and `safetensors` make their own choices about order, padding and metadata), so files saved
by those tools are worth adding next to these, with their provenance.

## Files

- `manifest.json`: counts per format, then one entry per item: `id`, `format`, `covers`, `valid`
  (and `invalid_because`), `files` (path, bytes, SHA-256), and what the format holds (see above).
- `source/make_sources.py`: the items as Python data; writes `source/spec.json`. To add a case,
  append it there and run
  `python3 source/make_sources.py && python3 build_corpus.py && python3 verify_corpus.py`.
- `build_corpus.py`: rebuilds `formats/` and `manifest.json` from `source/spec.json` (Python 3.12+,
  standard library only). All files are byte-identical across platforms and Python versions. The
  SQLite files come out identical with SQLite 3.45.1 (Python 3.12 on Ubuntu 24.04, what CI uses) and
  3.53.1 (Python 3.13) because `secure_delete` zeroes freed space; a future SQLite release could lay
  pages out differently, and CI's rebuild check would then say so.
- `verify_corpus.py`: reads every file back with its own readers, written from the specifications
  and sharing no code with the builder: GGUF (including Q8_0/Q4_0/Q4_K dequantisation), safetensors
  (with the reference loader's rules: header bounds, contiguous non-overlapping offsets), NPY
  headers, PyTorch checkpoints through an allow-list unpickler that imports nothing, Parquet
  (Thrift compact, RLE/bit-packing hybrid, dictionaries, Snappy, raw-block Zstandard with XXH64),
  and a SQLite B-tree walker checked against the `sqlite3` module. Prints `ALL OK`.
- `crosscheck_reference_libs.py`: optional, not in CI. Reads the files with numpy, safetensors,
  gguf-py, torch and pyarrow when they are installed and compares with the manifest.

## How it was generated

1. Wrote the items as data in `source/make_sources.py` and generated `source/spec.json`.
2. Wrote each format from its specification in `build_corpus.py`.
3. Wrote the verifier; flipped one byte in each of the 63 files in turn (with the manifest hash
   updated, so only the readers could notice): every change in a valid file's data or structure
   was caught, except bytes the formats leave unused (free space inside SQLite pages, a zip
   central-directory field PyTorch ignores). That run found two bugs in the first build: Parquet
   `total_uncompressed_size` was written as the compressed size, and two tokenizer merges had no
   tokens for their parts.
4. Cross-checked (December 2026): numpy 2.5.3 loads every `.npy`/`.npz` with the expected dtype,
   shape and values; `pickletools.dis` accepts the three pickles; `file` identifies the NPY,
   Parquet, SQLite, gzip and Zstandard files. gguf-py, safetensors, torch and pyarrow were not
   installed where this was built, so `crosscheck_reference_libs.py` has not been run with them yet:
   running it in an environment that has them (an Unsloth or llama.cpp install) and reporting the
   result is the most useful next contribution.
5. Built with Python 3.12 and 3.13 and compared hashes: identical.

## Reader behaviour it shows

- **JSON Lines and U+2028/U+2029:** `j03` keeps them raw inside strings, which is valid JSON.
  Python's `str.splitlines()` (and so any reader that uses it instead of splitting on `\n`)
  breaks those records in two; JavaScript's line handling does the same.
- **Python's `json` module** accepts `NaN` and lone surrogate escapes (`j90` lines 4 and 5) unless
  told otherwise; `verify_corpus.py` shows how to reject them.
- **numpy** reads `n10` (format 3.0) and the Zip64-in-local-header members of the `.npz` files.
