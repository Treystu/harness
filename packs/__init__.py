"""Committed data packs, shipped as a top-level package (S4, #1110).

This package exists so the wheel carries the packs directory: before it,
pyproject declared no packaging home for packs/, so an installed harness
silently ran on bootstrap fallbacks with an empty price table while a
repo checkout ran on the committed snapshot -- two different canonical
data sets for the same code. The data files are the product; this module
intentionally contains no code.
"""
