"""Pack data shipped with the package, so an installed runtime can read it.

The readers open ``<package parent>/packs`` by path -- ``routing_table`` loads
``tiers.snapshot.json`` (the price data), ``endpoint_pricing`` and ``config``
read ``fireworks.endpoints.json``, and ``cli``, ``jev_packs``, ``agent_eval``
and ``mcp_surface`` resolve the rest. A wheel that omits this directory still
imports, then runs on the bootstrap tier table with no prices and drops the
Fireworks ids from the direct pool with a warning, so the directory is declared
as a package (this file) and its JSON files are listed in
``[tool.setuptools.package-data]`` in ``pyproject.toml``.

This module carries no code on purpose: importing it does nothing.
"""
