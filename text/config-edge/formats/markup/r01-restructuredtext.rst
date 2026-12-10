=====================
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
