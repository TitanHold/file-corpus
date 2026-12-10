#!/usr/bin/env python3
"""
make_sources.py: write the hand-specified files of the model-edge corpus to source/spec.json.

spec.json is what every file is written from, and it is the ground truth: which tensors,
metadata, rows and records each file is *meant* to hold. Readers are checked against these
intentions, not against what some other library made of the files.

Usage:  python3 source/make_sources.py   (rewrites source/spec.json)

Everything is synthetic. Tensor values come from small recipes ("ramp", "quarters", "ints",
"bools", "quant") that build_corpus.py expands; every float recipe gives values that are exact
in every float type they are stored in (multiples of 1/8 or 1/4), so the decoded values of a
F16, BF16 or FP8 tensor are known exactly, without rounding questions.
"""

from __future__ import annotations

import json
import os
from typing import Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))


# ---------------------------------------------------------------- value recipes

def ramp(seed: int = 0) -> Dict:
    """((i*7 + seed*13) mod 31 - 15) / 8: multiples of 1/8 in [-1.875, 1.875]; exact in
    F64, F32, F16, BF16 and FP8 E4M3."""
    return {"ramp": seed}


def quarters(seed: int = 0) -> Dict:
    """((i*3 + seed) mod 15 - 7) / 4: multiples of 1/4 in [-1.75, 1.75]; exact in FP8 E5M2 too."""
    return {"quarters": seed}


def ints(seed: int, lo: int, hi: int) -> Dict:
    """lo + (i*37 + seed*11) mod (hi - lo + 1)."""
    return {"ints": seed, "lo": lo, "hi": hi}


def bools(seed: int = 0) -> Dict:
    """True where (i*5 + seed) mod 3 == 0."""
    return {"bools": seed}


def quant(seed: int) -> Dict:
    """Quantised blocks: build_corpus.py picks the integer codes and block scales from the seed
    (scales are powers of two), so the dequantised values are exact."""
    return {"quant": seed}


def T(name: str, dtype: str, shape: List[int], values: Dict) -> Dict:
    """A tensor. shape is in the row-major order of the format that stores it (safetensors,
    NumPy, PyTorch); for GGUF it is ggml's ne[] order, fastest-varying dimension first."""
    return {"name": name, "dtype": dtype, "shape": shape, "values": values}


# ---------------------------------------------------------------- GGUF

TOKENS = ["<unk>", "<s>", "</s>", "<|im_start|>", "<|im_end|>", "Ġthe", "Ġcorpus", "h", "e",
          "l", "o", "he", "ll", "hell", "hello", "é", "日本", "\U0001F600", " ", "\n"]
MERGES = ["h e", "l l", "he ll", "hell o"]
CHAT_TEMPLATE = ("{% for message in messages %}{{'<|im_start|>' + message['role'] + '\\n' + "
                 "message['content'] + '<|im_end|>' + '\\n'}}{% endfor %}"
                 "{% if add_generation_prompt %}{{ '<|im_start|>assistant\\n' }}{% endif %}")

LLAMA_META = [
    ["general.architecture", "string", "llama"],
    ["general.name", "string", "model-edge tiny llama"],
    ["general.file_type", "uint32", 1],
    ["general.quantization_version", "uint32", 2],
    ["llama.context_length", "uint32", 32768],
    ["llama.embedding_length", "uint32", 64],
    ["llama.block_count", "uint32", 1],
    ["llama.feed_forward_length", "uint32", 128],
    ["llama.attention.head_count", "uint32", 4],
    ["llama.attention.head_count_kv", "uint32", 2],
    ["llama.rope.freq_base", "float32", 10000.0],
    ["llama.attention.layer_norm_rms_epsilon", "float32", 1e-05],
]

TOKENIZER_META = [
    ["tokenizer.ggml.model", "string", "gpt2"],
    ["tokenizer.ggml.pre", "string", "default"],
    ["tokenizer.ggml.tokens", "array:string", TOKENS],
    ["tokenizer.ggml.token_type", "array:int32", [2, 3, 3, 3, 3] + [1] * (len(TOKENS) - 5)],
    ["tokenizer.ggml.merges", "array:string", MERGES],
    ["tokenizer.ggml.bos_token_id", "uint32", 1],
    ["tokenizer.ggml.eos_token_id", "uint32", 4],
    ["tokenizer.ggml.add_bos_token", "bool", True],
    ["tokenizer.chat_template", "string", CHAT_TEMPLATE],
]

GGUF: List[Dict] = [
    {
        "id": "g01-all-value-types",
        "file": "gguf/g01-all-value-types.gguf",
        "covers": ["GGUF v3 little-endian", "a metadata value of each of the 13 value types",
                   "arrays of integers, floats, bools and strings; an empty array; an array of arrays",
                   "UTF-8 keys and values, an empty string, a 64-bit integer above 2^53",
                   "F32, F16 and I32 tensors at the default 32-byte alignment"],
        "metadata": [
            ["general.architecture", "string", "llama"],
            ["general.name", "string", "all value types"],
            ["test.uint8", "uint8", 255],
            ["test.int8", "int8", -128],
            ["test.uint16", "uint16", 65535],
            ["test.int16", "int16", -32768],
            ["test.uint32", "uint32", 4294967295],
            ["test.int32", "int32", -2147483648],
            ["test.float32", "float32", 0.15625],
            ["test.bool_true", "bool", True],
            ["test.bool_false", "bool", False],
            ["test.string_empty", "string", ""],
            ["test.string_utf8", "string", "café 日本語 \U0001F600 שלום"],
            ["test.uint64", "uint64", 18446744073709551615],
            ["test.int64", "int64", -9007199254740993],
            ["test.float64", "float64", -2.5e-300],
            ["test.array_int32", "array:int32", [1, -2, 3, -4]],
            ["test.array_float32", "array:float32", [0.5, -0.25, 1024.0]],
            ["test.array_bool", "array:bool", [True, False, True]],
            ["test.array_string", "array:string", ["a", "", "üñî"]],
            ["test.array_empty", "array:uint8", []],
            ["test.array_of_arrays", "array:array", [["array:uint16", [1, 2]], ["array:string", ["x"]]]],
            ["test.ünicode_key", "string", "keys are UTF-8 too"],
        ],
        "tensors": [
            T("token_embd.weight", "F32", [8, 4], ramp(1)),
            T("output_norm.weight", "F16", [8], ramp(2)),
            T("positions", "I32", [5], ints(3, -1000, 1000)),
        ],
    },
    {
        "id": "g02-tokenizer-chat-template",
        "file": "gguf/g02-tokenizer-chat-template.gguf",
        "covers": ["llama architecture keys as llama.cpp writes them",
                   "BPE tokenizer: tokens (with byte-level Ġ, CJK, emoji), token types, merges",
                   "Jinja chat template (ChatML)", "BF16 tensor (ggml type 30)",
                   "one transformer block's tensor names"],
        "metadata": LLAMA_META + TOKENIZER_META,
        "tensors": [
            T("token_embd.weight", "BF16", [64, 20], ramp(4)),
            T("blk.0.attn_norm.weight", "F32", [64], ramp(5)),
            T("blk.0.attn_q.weight", "F16", [64, 64], ramp(6)),
            T("blk.0.attn_k.weight", "F16", [64, 32], ramp(7)),
            T("output_norm.weight", "F32", [64], ramp(8)),
        ],
    },
    {
        "id": "g03-quantized-blocks",
        "file": "gguf/g03-quantized-blocks.gguf",
        "covers": ["block-quantised tensors: Q8_0 (34-byte blocks of 32), Q4_0 (18-byte blocks of 32),"
                   " Q4_K (144-byte super-blocks of 256 with 6-bit packed scales and mins)",
                   "general.file_type 15 (MOSTLY_Q4_K_M)",
                   "tensor data not in the order of the tensor infos"],
        "metadata": [m if m[0] != "general.file_type" else ["general.file_type", "uint32", 15]
                     for m in LLAMA_META],
        "tensors": [
            T("blk.0.ffn_down.weight", "Q4_K", [256, 2], quant(1)),
            T("blk.0.ffn_up.weight", "Q8_0", [64, 3], quant(2)),
            T("blk.0.ffn_gate.weight", "Q4_0", [64, 3], quant(3)),
            T("blk.0.ffn_norm.weight", "F32", [64], ramp(9)),
        ],
        "data_order": [3, 0, 2, 1],
    },
    {
        "id": "g04-custom-alignment",
        "file": "gguf/g04-custom-alignment.gguf",
        "covers": ["general.alignment = 64: header padding and every tensor start on 64-byte boundaries",
                   "tensors whose sizes are not multiples of the alignment (padding between them)",
                   "I8, I16, I64 and F64 tensors; a 4-D tensor"],
        "alignment": 64,
        "metadata": [["general.architecture", "string", "llama"], ["general.alignment", "uint32", 64]],
        "tensors": [
            T("a.i8", "I8", [3], ints(1, -128, 127)),
            T("b.i16", "I16", [5], ints(2, -32768, 32767)),
            T("c.i64", "I64", [2], ints(3, -(1 << 62), 1 << 62)),
            T("d.f64", "F64", [3], ramp(10)),
            T("e.f32.4d", "F32", [2, 3, 2, 2], ramp(11)),
        ],
    },
    {
        "id": "g05-vocab-only",
        "file": "gguf/g05-vocab-only.gguf",
        "covers": ["no tensors at all (tokenizer-only GGUF, as llama.cpp's --vocab-only writes)",
                   "the file ends right after the metadata, with no padding or data section"],
        "metadata": [["general.architecture", "string", "llama"], ["general.name", "string", "vocab only"]]
        + TOKENIZER_META,
        "tensors": [],
    },
    {
        "id": "g06-lora-adapter",
        "file": "gguf/g06-lora-adapter.gguf",
        "covers": ["LoRA adapter GGUF as llama.cpp's convert_lora_to_gguf.py writes it: general.type"
                   " adapter, adapter.type lora, adapter.lora.alpha",
                   "lora_a / lora_b tensor pairs for one projection"],
        "metadata": [
            ["general.architecture", "string", "llama"],
            ["general.type", "string", "adapter"],
            ["general.name", "string", "guap-admin-lora-safety (synthetic)"],
            ["adapter.type", "string", "lora"],
            ["adapter.lora.alpha", "float32", 16.0],
        ],
        "tensors": [
            T("blk.0.attn_q.weight.lora_a", "F32", [64, 8], ramp(12)),
            T("blk.0.attn_q.weight.lora_b", "F32", [8, 64], ramp(13)),
        ],
    },
    {
        "id": "g07-big-endian",
        "file": "gguf/g07-big-endian.gguf",
        "covers": ["big-endian GGUF (gguf-py --bigendian): every number in the header, metadata and"
                   " tensor data is big-endian; the magic stays the bytes 'GGUF'; a reader detects it"
                   " because the version reads as 0x03000000 little-endian"],
        "endian": "big",
        "metadata": [["general.architecture", "string", "llama"], ["general.name", "string", "big endian"],
                     ["test.int32", "int32", -2], ["test.array_uint16", "array:uint16", [1, 256]]],
        "tensors": [T("token_embd.weight", "F32", [4, 2], ramp(14)), T("norm", "F16", [4], ramp(15))],
    },
    {
        "id": "g08-split",
        "files": ["gguf/g08-split-00001-of-00002.gguf", "gguf/g08-split-00002-of-00002.gguf"],
        "covers": ["a model split across two files as llama-gguf-split writes it: split.no,"
                   " split.count, split.tensors.count; metadata only in the first shard"],
        "split": [
            {"metadata": [["general.architecture", "string", "llama"],
                          ["general.name", "string", "split model"],
                          ["split.no", "uint16", 0], ["split.count", "uint16", 2],
                          ["split.tensors.count", "int32", 3]],
             "tensors": [T("token_embd.weight", "F32", [16, 4], ramp(16)),
                         T("blk.0.attn_norm.weight", "F32", [16], ramp(17))]},
            {"metadata": [["split.no", "uint16", 1], ["split.count", "uint16", 2],
                          ["split.tensors.count", "int32", 3]],
             "tensors": [T("output.weight", "F16", [16, 4], ramp(18))]},
        ],
    },
    {
        "id": "g90-truncated",
        "file": "gguf/g90-truncated.gguf",
        "invalid": "the file stops 100 bytes into the data section; the last tensor's data is missing",
        "covers": ["negative fixture: a download cut short; a reader must report it, not read past the end"],
        "metadata": [["general.architecture", "string", "llama"]],
        "tensors": [T("a", "F32", [32], ramp(19)), T("b", "F32", [32], ramp(20))],
        "truncate_data_to": 100,
    },
    {
        "id": "g91-misaligned-offset",
        "file": "gguf/g91-misaligned-offset.gguf",
        "invalid": "the second tensor's offset (130) is not a multiple of the 32-byte alignment",
        "covers": ["negative fixture: tensor offset that breaks the alignment rule"],
        "metadata": [["general.architecture", "string", "llama"]],
        "tensors": [T("a", "F32", [32], ramp(21)), T("b", "F32", [4], ramp(22))],
        "offset_override": {"b": 130},
    },
]


# ---------------------------------------------------------------- safetensors

SAFETENSORS: List[Dict] = [
    {
        "id": "s01-basic-dtypes",
        "file": "safetensors/s01-basic-dtypes.safetensors",
        "covers": ["F32, F16, BF16, I64, BOOL and U8 tensors", "__metadata__ {\"format\": \"pt\"}",
                   "header padded with spaces to a multiple of 8, as the reference writer does",
                   "header keys sorted by dtype size then name (reference writer order)"],
        "metadata": {"format": "pt"},
        "tensors": [
            T("model.embed_tokens.weight", "F32", [4, 8], ramp(1)),
            T("model.norm.weight", "F16", [8], ramp(2)),
            T("lm_head.weight", "BF16", [4, 8], ramp(3)),
            T("position_ids", "I64", [1, 6], ints(4, 0, 5)),
            T("attention_mask", "BOOL", [2, 3], bools(1)),
            T("byte_table", "U8", [16], ints(5, 0, 255)),
        ],
    },
    {
        "id": "s02-edge-shapes-and-dtypes",
        "file": "safetensors/s02-edge-shapes-and-dtypes.safetensors",
        "covers": ["a 0-d (scalar) tensor with shape []", "zero-element tensors (shape [0] and [3, 0]):"
                   " begin == end", "F64, I8, I16, U16, I32, U32, U64, FP8 E4M3 and FP8 E5M2",
                   "UTF-8 and dotted/slashed tensor names", "header keys in a different order from the"
                   " data", "no __metadata__", "header padded with spaces past the minimum"],
        "header_order": "reverse",
        "header_pad_to": 64,
        "tensors": [
            T("scalar", "F64", [], ramp(5)),
            T("empty", "F32", [0], ramp(6)),
            T("empty.2d", "F16", [3, 0], ramp(7)),
            T("i8", "I8", [7], ints(1, -128, 127)),
            T("i16", "I16", [3], ints(2, -32768, 32767)),
            T("u16", "U16", [3], ints(3, 0, 65535)),
            T("i32", "I32", [2, 2], ints(4, -2147483648, 2147483647)),
            T("u32", "U32", [3], ints(5, 0, 4294967295)),
            T("u64", "U64", [2], ints(6, 0, 18446744073709551615)),
            T("fp8.e4m3", "F8_E4M3", [2, 5], ramp(8)),
            T("fp8.e5m2", "F8_E5M2", [2, 5], quarters(1)),
            T("café/日本.weight", "F32", [2], ramp(9)),
        ],
    },
    {
        "id": "s03-sharded",
        "files": ["safetensors/s03-sharded/model-00001-of-00002.safetensors",
                  "safetensors/s03-sharded/model-00002-of-00002.safetensors",
                  "safetensors/s03-sharded/model.safetensors.index.json"],
        "covers": ["a checkpoint split in two shards with model.safetensors.index.json"
                   " (metadata.total_size, weight_map) as transformers' save_pretrained writes it"],
        "shards": [
            [T("model.embed_tokens.weight", "BF16", [16, 8], ramp(10)),
             T("model.layers.0.self_attn.q_proj.weight", "BF16", [8, 8], ramp(11))],
            [T("model.layers.0.mlp.down_proj.weight", "BF16", [8, 16], ramp(12)),
             T("model.norm.weight", "BF16", [8], ramp(13))],
        ],
        "metadata": {"format": "pt"},
    },
    {
        "id": "s04-peft-lora-adapter",
        "files": ["safetensors/s04-peft-lora-adapter/adapter_model.safetensors",
                  "safetensors/s04-peft-lora-adapter/adapter_config.json"],
        "covers": ["a PEFT LoRA adapter as Unsloth/PEFT save it: base_model.model.* lora_A/lora_B names,"
                   " adapter_config.json with r, lora_alpha, target_modules"],
        "metadata": {"format": "pt"},
        "tensors": [
            T("base_model.model.model.layers.0.self_attn.q_proj.lora_A.weight", "F32", [8, 64], ramp(14)),
            T("base_model.model.model.layers.0.self_attn.q_proj.lora_B.weight", "F32", [64, 8], ramp(15)),
            T("base_model.model.model.layers.0.self_attn.v_proj.lora_A.weight", "F32", [8, 64], ramp(16)),
            T("base_model.model.model.layers.0.self_attn.v_proj.lora_B.weight", "F32", [64, 8], ramp(17)),
        ],
        "adapter_config": {
            "alpha_pattern": {}, "auto_mapping": None,
            "base_model_name_or_path": "unsloth/gemma-4-E4B-it", "bias": "none",
            "fan_in_fan_out": False, "inference_mode": True, "init_lora_weights": True,
            "lora_alpha": 16, "lora_dropout": 0.0, "modules_to_save": None, "peft_type": "LORA",
            "r": 8, "rank_pattern": {}, "revision": None, "target_modules": ["q_proj", "v_proj"],
            "task_type": "CAUSAL_LM", "use_dora": False, "use_rslora": False,
        },
    },
    {
        "id": "s90-header-too-long",
        "file": "safetensors/s90-header-too-long.safetensors",
        "invalid": "the 8-byte header length says 1,000,000 bytes; the file is far shorter",
        "covers": ["negative fixture: header length beyond the end of the file"],
        "tensors": [T("a", "F32", [4], ramp(18))],
        "header_len_override": 1000000,
    },
    {
        "id": "s91-overlapping-offsets",
        "file": "safetensors/s91-overlapping-offsets.safetensors",
        "invalid": "tensor b's data_offsets [8, 24] overlap tensor a's [0, 16]; the reference loader"
                   " rejects overlapping or non-contiguous offsets",
        "covers": ["negative fixture: overlapping data_offsets"],
        "tensors": [T("a", "F32", [4], ramp(19)), T("b", "F32", [4], ramp(20))],
        "offsets_override": {"a": [0, 16], "b": [8, 24]},
    },
]


# ---------------------------------------------------------------- NumPy

NUMPY: List[Dict] = [
    {"id": "n01-f4-2d", "file": "numpy/n01-f4-2d.npy", "version": [1, 0],
     "covers": ["format 1.0, '<f4', C order, 2-D"], "dtype": "<f4", "shape": [3, 4], "values": ramp(1)},
    {"id": "n02-big-endian-i4", "file": "numpy/n02-big-endian-i4.npy", "version": [1, 0],
     "covers": ["big-endian '>i4'"], "dtype": ">i4", "shape": [5], "values": ints(1, -100000, 100000)},
    {"id": "n03-fortran-order", "file": "numpy/n03-fortran-order.npy", "version": [1, 0],
     "covers": ["fortran_order True: the bytes are column-major"], "dtype": "<f8", "shape": [2, 3],
     "values": ramp(2), "fortran": True},
    {"id": "n04-scalar", "file": "numpy/n04-scalar.npy", "version": [1, 0],
     "covers": ["0-d array: shape ()"], "dtype": "<i8", "shape": [], "values": ints(2, 41, 43)},
    {"id": "n05-empty", "file": "numpy/n05-empty.npy", "version": [1, 0],
     "covers": ["zero-size array: shape (0, 3); no data after the header"], "dtype": "<f4", "shape": [0, 3],
     "values": ramp(3)},
    {"id": "n06-bool", "file": "numpy/n06-bool.npy", "version": [1, 0],
     "covers": ["'|b1' booleans, one byte each"], "dtype": "|b1", "shape": [2, 5], "values": bools(2)},
    {"id": "n07-unicode", "file": "numpy/n07-unicode.npy", "version": [1, 0],
     "covers": ["'<U6' fixed-width UCS-4 strings, NUL-padded; non-BMP character"],
     "dtype": "<U6", "shape": [4], "strings": ["a", "café", "日本語", "\U0001F600x"]},
    {"id": "n08-structured", "file": "numpy/n08-structured.npy", "version": [1, 0],
     "covers": ["structured dtype (record array): '<i4', '<f8' and 'S4' fields; the descr is a list"],
     "dtype": [["id", "<i4"], ["score", "<f8"], ["tag", "|S4"]],
     "records": [[1, 0.5, "abc"], [2, -1.25, "wxyz"], [3, 0.0, ""]]},
    {"id": "n09-version-2", "file": "numpy/n09-version-2.npy", "version": [2, 0],
     "covers": ["format 2.0: 4-byte header length (numpy writes it when the header exceeds 65,535"
                " bytes; any reader must accept it for small headers too)"],
     "dtype": "<f4", "shape": [2, 2], "values": ramp(4)},
    {"id": "n10-version-3-utf8", "file": "numpy/n10-version-3-utf8.npy", "version": [3, 0],
     "covers": ["format 3.0: header in UTF-8 (a non-ASCII field name)"],
     "dtype": [["größe", "<i2"]], "records": [[7], [-7]]},
    {"id": "n11-complex64", "file": "numpy/n11-complex64.npy", "version": [1, 0],
     "covers": ["'<c8' complex64 (pairs of float32)"], "dtype": "<c8", "shape": [3], "values": ramp(5)},
    {"id": "n12-f2", "file": "numpy/n12-f2.npy", "version": [1, 0],
     "covers": ["'<f2' half precision"], "dtype": "<f2", "shape": [6], "values": ramp(6)},
    {"id": "n13-embedding-cache", "file": "numpy/n13-embedding-cache.npy", "version": [1, 0],
     "covers": ["an embedding cache like guap-ai's eval_retrieval_embeddings.py writes: (8, 384) float32"],
     "dtype": "<f4", "shape": [8, 384], "values": ramp(7)},
    {"id": "z01-npz-stored", "file": "numpy/z01-npz-stored.npz", "kind": "npz",
     "covers": ["np.savez: a stored zip of .npy members (arr_0.npy, named keys), with Zip64 extra fields"
                " in the local headers as numpy writes them (force_zip64)"],
     "members": ["n01-f4-2d", "n04-scalar", "n08-structured"], "names": ["arr_0", "x", "records"],
     "method": "store"},
    {"id": "z02-npz-compressed", "file": "numpy/z02-npz-compressed.npz", "kind": "npz",
     "covers": ["np.savez_compressed: deflated members"],
     "members": ["n13-embedding-cache", "n07-unicode"], "names": ["embeddings", "labels"],
     "method": "deflate"},
]


# ---------------------------------------------------------------- PyTorch

PYTORCH: List[Dict] = [
    {"id": "p01-state-dict", "file": "pytorch/p01-state-dict.pt",
     "covers": ["torch.save zip format: archive/data.pkl (pickle protocol 2), archive/data/<key>"
                " storages, byteorder, version, .data/serialization_id; members aligned to 64 bytes"
                " with 'FB' padding extra fields; stored, not compressed",
                "state dict as an OrderedDict of _rebuild_tensor_v2 calls with persistent storage ids"],
     "tensors": [T("embed.weight", "F32", [4, 8], ramp(1)), T("norm.weight", "F16", [8], ramp(2)),
                 T("step", "I64", [], ints(1, 100, 200))]},
    {"id": "p02-shared-storage-views", "file": "pytorch/p02-shared-storage-views.bin",
     "covers": ["pytorch_model.bin naming", "two tensors that are views of one storage (offset, stride):"
                " a transposed view and a slice", "BF16 storage"],
     "storage": {"dtype": "BF16", "numel": 24, "values": ramp(3)},
     "views": [{"name": "w", "offset": 0, "size": [4, 6], "stride": [6, 1]},
               {"name": "w_t", "offset": 0, "size": [6, 4], "stride": [1, 6]},
               {"name": "row2", "offset": 12, "size": [6], "stride": [1]}]},
    {"id": "p90-unsafe-global", "file": "pytorch/p90-unsafe-global.pt",
     "invalid": "data.pkl calls builtins.print: torch.load(weights_only=True) and any allow-list"
                " unpickler must refuse it. The call itself is harmless (it prints a line)",
     "covers": ["negative fixture: a checkpoint whose pickle reaches a global outside the tensor"
                " rebuild allow-list, for pickle scanners and weights_only loaders"],
     "tensors": [T("w", "F32", [2], ramp(4))],
     "unsafe_call": ["builtins", "print", "model-edge p90: this pickle called builtins.print"]},
]


# ---------------------------------------------------------------- Parquet

SFT_ROWS = [
    # id, domain, title, approx_tokens, score (None = null), in_force
    [1, "rfcs", "RFC 9110 HTTP Semantics", 1480, 0.875, True],
    [2, "rfcs", "RFC 9293 Transmission Control Protocol", 1502, None, True],
    [3, "windows", "Get-WinEvent", 642, 0.5, True],
    [4, "rust", "The Rustonomicon: Ownership", 911, -0.25, True],
    [5, "rfcs", "RFC 793 Transmission Control Protocol", 1499, None, False],
    [6, "python", "PEP 8 – Style Guide", 1200, 1.0, True],
    [7, "web", "<dialog>: The Dialog element", 377, 0.125, True],
    [8, "rust", "Tokio tutorial: spawning", 820, None, True],
    [9, "ubuntu", "netplan YAML: café 日本", 15, 0.0, True],
    [10, "rfcs", "", 0, -1.5, False],
]

PARQUET: List[Dict] = [
    {"id": "q01-plain-uncompressed", "file": "parquet/q01-plain-uncompressed.parquet",
     "covers": ["PLAIN encoding, data page v1, UNCOMPRESSED", "INT64, BYTE_ARRAY (STRING), INT32,"
                " DOUBLE and BOOLEAN columns", "an OPTIONAL column with nulls: RLE definition levels",
                "an empty string value"],
     "codec": "UNCOMPRESSED", "page": "v1", "dictionary": [], "row_groups": [10]},
    {"id": "q02-snappy-dictionary", "file": "parquet/q02-snappy-dictionary.parquet",
     "covers": ["SNAPPY codec (literals and copies)", "dictionary page + RLE_DICTIONARY data page"
                " (bit-packed indices) for the repeated 'domain' strings", "column statistics"
                " (min_value/max_value/null_count)"],
     "codec": "SNAPPY", "page": "v1", "dictionary": ["domain"], "row_groups": [10], "statistics": True},
    {"id": "q03-gzip-v2-pages", "file": "parquet/q03-gzip-v2-pages.parquet",
     "covers": ["GZIP codec (RFC 1952 members)", "DATA_PAGE_V2: levels stored uncompressed before the"
                " compressed values, num_nulls, num_rows", "page CRC32 in every page header"],
     "codec": "GZIP", "page": "v2", "dictionary": [], "row_groups": [10], "crc": True},
    {"id": "q04-zstd-row-groups", "file": "parquet/q04-zstd-row-groups.parquet",
     "covers": ["ZSTD codec (frames with raw blocks and a content checksum)", "three row groups of"
                " 4, 4 and 2 rows", "key-value metadata like a Hugging Face export ('huggingface'"
                " JSON)"],
     "codec": "ZSTD", "page": "v1", "dictionary": ["domain"], "row_groups": [4, 4, 2],
     "kv": [["huggingface", "{\"info\": {\"features\": {\"id\": {\"dtype\": \"int64\", \"_type\": \"Value\"}}}}"],
            ["writer.note", "model-edge q04"]]},
    {"id": "q05-nested-list", "file": "parquet/q05-nested-list.parquet",
     "covers": ["a LIST column (3-level list / element encoding): repetition levels and definition"
                " levels for a null list, an empty list, a list with a null element"],
     "codec": "UNCOMPRESSED", "page": "v1", "nested": True,
     "lists": [[1, 2, 3], None, [], [4, None, 5], [6]]},
]


# ---------------------------------------------------------------- SQLite

SQLITE: List[Dict] = [
    {"id": "d01-schema-objects", "file": "sqlite/d01-schema-objects.sqlite",
     "covers": ["INTEGER, REAL, TEXT, BLOB and NULL values", "a rowid table, a WITHOUT ROWID table, a"
                " STRICT table, an index, a view, a trigger and a generated column",
                "user_version and application_id set in the header"]},
    {"id": "d02-fts5-rag-index", "file": "sqlite/d02-fts5-rag-index.sqlite",
     "covers": ["guap-ai's offline RAG index schema: chunks table + external-content FTS5 table"
                " (porter unicode61) + lineages; the FTS5 shadow tables (_data, _idx, _docsize, _config)"]},
    {"id": "d03-utf16le", "file": "sqlite/d03-utf16le.sqlite",
     "covers": ["database text encoding UTF-16le (header byte 56 = 2): every TEXT value and the schema"
                " stored as UTF-16"]},
    {"id": "d04-overflow-small-pages", "file": "sqlite/d04-overflow-small-pages.sqlite",
     "covers": ["page size 512", "a 20,000-byte BLOB and a 5,000-character TEXT spilled onto overflow"
                " page chains", "a multi-level table B-tree (interior pages)"]},
    {"id": "d05-freelist-autovacuum", "file": "sqlite/d05-freelist-autovacuum.sqlite",
     "covers": ["auto_vacuum = INCREMENTAL: pointer-map pages", "deleted rows left on the freelist"
                " (trunk and leaf pages)"]},
    {"id": "d06-json-jsonb", "file": "sqlite/d06-json-jsonb.sqlite",
     "covers": ["JSON stored as TEXT and as SQLite's binary JSONB (BLOB) side by side"]},
]


# ---------------------------------------------------------------- JSONL

JSONL: List[Dict] = [
    {"id": "j01-chatml-sft", "file": "jsonl/j01-chatml-sft.jsonl",
     "covers": ["ChatML SFT records as guap-ai's build_dataset.py writes them: messages (system,"
                " user, assistant) plus metadata", "LF line endings, final newline"]},
    {"id": "j02-bom-crlf-blank", "file": "jsonl/j02-bom-crlf-blank.jsonl",
     "covers": ["UTF-8 BOM before the first record", "CRLF line endings", "blank and whitespace-only"
                " lines between records", "no newline after the last record"]},
    {"id": "j03-unicode-escapes", "file": "jsonl/j03-unicode-escapes.jsonl",
     "covers": ["the same text raw and as \\u escapes, surrogate pairs for astral characters",
                "raw U+2028/U+2029 inside strings (valid JSON, but they end a line in JavaScript"
                " and in Python's str.splitlines())", "NFC and NFD spellings", "a NUL escape",
                "right-to-left text"]},
    {"id": "j04-numbers-and-keys", "file": "jsonl/j04-numbers-and-keys.jsonl",
     "covers": ["integers above 2^53 and above 2^64", "-0, 1E400 (overflows a double), 5e-324",
                "1.0 vs 1", "duplicate keys (last one wins in most parsers)", "deep nesting (64 levels)"]},
    {"id": "j05-long-record", "file": "jsonl/j05-long-record.jsonl",
     "covers": ["a 300,000-byte record between two short ones (line-buffer limits)"]},
    {"id": "j06-compressed", "files": ["jsonl/j06-chatml-sft.jsonl.gz", "jsonl/j06-chatml-sft.jsonl.zst"],
     "covers": ["j01 gzip- and Zstandard-compressed, as dataset hubs ship them"]},
    {"id": "j90-invalid-lines", "file": "jsonl/j90-invalid-lines.jsonl",
     "invalid": "lines 2-7 are not valid JSON (or not valid Unicode); lines 1 and 8 are",
     "covers": ["negative fixture: trailing comma, single quotes, NaN, a lone surrogate escape,"
                " a raw invalid UTF-8 byte, a truncated record"]},
]


# ---------------------------------------------------------------- Hugging Face model folder

HF = {
    "id": "h01-hf-model-folder",
    "dir": "hf-model/h01-tiny-llama",
    "covers": ["a complete Hugging Face model folder: config.json, generation_config.json,"
               " tokenizer.json (byte-level BPE with merges and added tokens), tokenizer_config.json"
               " with a chat template, special_tokens_map.json, model.safetensors"],
    "tensors": [T("model.embed_tokens.weight", "BF16", [20, 16], ramp(30)),
                T("model.norm.weight", "BF16", [16], ramp(31)),
                T("lm_head.weight", "BF16", [20, 16], ramp(32))],
}


def main() -> None:
    spec = {
        "gguf": GGUF, "safetensors": SAFETENSORS, "numpy": NUMPY, "pytorch": PYTORCH,
        "parquet": {"rows": SFT_ROWS, "files": PARQUET}, "sqlite": SQLITE, "jsonl": JSONL,
        "hf": HF, "tokens": TOKENS, "merges": MERGES, "chat_template": CHAT_TEMPLATE,
    }
    path = os.path.join(HERE, "spec.json")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(spec, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
