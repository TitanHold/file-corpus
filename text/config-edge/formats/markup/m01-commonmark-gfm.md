---
title: Corpus Markdown edge cases
tags: [corpus, markdown]
---

# Overview #

Plain paragraph with `inline # code`, a [link](https://example.org/a "Title"),
a reference [link][ref] and an autolink <https://example.org/auto>.

\# not a heading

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
