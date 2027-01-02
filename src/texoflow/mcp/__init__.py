"""Tools from MCP servers: programs on this computer, or services at an address.

``config`` and ``command`` say what may stand in ``texo.toml``. ``lock`` keeps the definitions of
the tools, ``trust`` what the person at this computer agreed to. ``launch`` and ``http`` reach a
server, ``client`` keeps it open for one run, and ``results`` turns its answers into plain data.

Only ``client``, ``http`` and the command ``texo mcp trust`` need the ``[mcp]`` extra; the SDK is
imported when the first server is used.
"""
