"""How the Claude Code plugin starts Vacho (.claude-plugin/plugin.json): this folder's code with the exact
library versions in requirements.txt.

Claude Code gives an MCP server 30 seconds to answer. Up to 0.59.0 the plugin used `uvx --from <folder>`,
which installed every library again whenever one of them, or Vacho, had a new version: over 20 seconds on
some Windows PCs, so some days Claude Code gave up on Vacho. With pinned versions uv installs them once and
reuses them, also after updating Vacho. uv only uses an installation once it is complete, so one that
Claude Code cuts short does not leave a broken copy (`uv sync` on a fixed folder did).
"""
from vacho.server import main

main()
