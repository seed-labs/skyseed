/* Filter the drawing. Route queries always use the complete plan. */
function planLayers(data, redraw) {
  const groups = new Map(data.groups.map(g => [g.group_id, g]));
  const shells = data.groups.filter(g => g.kind === 'shell');
  const shellOf = new Map();
  for (const node of data.nodes) {
    let group = groups.get(node.group_id);
    while (group && group.kind !== 'shell') group = groups.get(group.parent_id);
    if (group) shellOf.set(node.node_id, group.group_id);
  }
  const colors = new Map(shells.map((g, i) => [g.group_id, palette[i % palette.length]]));
  const hidden = new Set();
  const panel = byId('shellLayers');
  panel.hidden = !shells.length;
  for (const shell of shells) {
    const title = groups.get(shell.parent_id)?.group_id;
    const label = document.createElement('label'), box = document.createElement('input');
    box.type = 'checkbox'; box.checked = true; box.value = shell.group_id;
    label.style.color = colors.get(shell.group_id);
    label.title = [title, shell.group_id].filter(Boolean).join(' / ');
    label.append(box, shell.group_id); panel.append(label);
    box.onchange = () => { if (box.checked) hidden.delete(box.value); else hidden.add(box.value); redraw(); };
  }
  byId('planZoom').oninput = redraw;
  byId('pointSize').oninput = redraw;
  return {
    visible: id => !hidden.has(shellOf.get(id)),
    color: id => colors.get(shellOf.get(id)) || '#83a8ff',
    shell: id => shellOf.get(id),
    radius: () => Number(byId('pointSize').value),
    zoom: () => Number(byId('planZoom').value) / 100,
    reset() {
      hidden.clear();
      for (const box of panel.querySelectorAll('input')) box.checked = true;
    }
  };
}
