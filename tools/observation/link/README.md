# Link plan inspection

**English** · [中文](README.zh-CN.md)

Inspect actual [Link](../../../src/skyseed/pc/link/README.md) decisions,
setup timing, operational connections and base/execution branch differences.

Use `write_link` from the [saved-artifact tools](../README.md), passing Scene,
both LinkPlan files and drawing context. The tool no longer builds a demo scene
or replans; open the exported `index.html` directly.

- Toggle individual Scene shells, change the zoom, or resize satellite points. The connection list follows the visible shells and shows 100 entries per page.
- **Inter-shell links only** shows links between satellites in distinct Scene shells. Select one shell pair to filter the drawing, counts, connection list and timed operations. The selection follows the timeline. Append `?crossShell=1` to open in this view.
- Drag the globe; choose a node, connection or exact event to inspect it.
- Selection highlights; **Focus** isolates it. **Overview** restores the whole scene.
- Enable candidate lines to compare opportunities against adopted selections.
- Switch base / execution / comparison; pink identifies availability or property differences.
  Single-branch views show that branch's operational connections; the candidate
  overlay adds only recorded physical opportunities, without treating them as operational.
- The timeline includes actual operation times. Details retain both directional
  reports, effective properties and model fields. Missing evaluation history
  remains unknown. Candidate evidence is explicitly labelled with its latest
  recorded evaluation time, not falsely presented as a fresh intermediate query.
- **Plan details** opens `plans/index.html` with the current connection/node, time
  and branch selected (comparison opens execution). Switch batches or filter initial
  entries and new operations; expand full fields or follow a row back to the graph.
  The graph shows state at that time, after any operations at the interval start.
  Download `base_link.plan` or `execution_link.plan` to reuse the original batches.

`inspection_data(scene, base_plans, execution_plans, positions=..., evaluations=..., timestamps=...)`
reads plans, a saved position mapping and optional JSON observations without
calling Physical. Extra timestamps need saved positions; actual events always
remain visible. `write_inspection` exports a self-contained page and `link.json`.
The standard file entry also writes a continuous timeline, a single-plan selector and original-batch details.
