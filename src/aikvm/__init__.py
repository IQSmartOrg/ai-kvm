"""ai-kvm: an AI agent on a Mac sees and operates a separate, authorized computer.

Eyes: a capture backend (capture/, e.g. a USB capture card via ffmpeg).
Hands: an input device backend (devices/, e.g. a Raspberry Pi USB keyboard/mouse
gadget over HTTP); how a device is set up lives in provisioning/. The MCP server
(server.py) connects both to the agent. cli.py is the `aikvm` command.
"""

__version__ = "0.2.0"
