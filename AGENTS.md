## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).

## Design taste

Before any UI work, read the canvas in `taste/nothing-playground/index.html`:
its `:root` values, the header rules (Feels / Rules / Swaps / Avoid), then the pieces
of the kinds the work needs (Palette, Fonts, Type scale, Signature, Button, Controls,
Card, Application). Copy the `:root` block as is, reuse the pieces' CSS directly, and
hold every rule and Avoid. Where the canvas is silent, choose what the Application
piece would. This replaces `DESIGN.md` for UI work: where they disagree, follow the canvas.
Never bring in the source's name, logo, words or pictures; `source.png` is a private reference only.
