/* Room → Freezer → Rack → Box dropdowns that follow each other.
 *
 * Markup: a container holding four  <div class="pp-field" data-place="room|freezer|rack|box" data-name="...">  wrappers.
 * Each list is filled from the lab's saved places; its last option, "+ New …", swaps the list for a text box
 * (with a link back to the list). Names in a list are matched without regard to case.
 *
 *   const pp = PlacePicker(container, tree, { boxMode: 'pick' | 'new', onChange(values) {} });
 *   pp.values()      -> { room, freezer, rack, box, existingBox }
 *   pp.set({room, freezer, rack, box})
 *   pp.setTree(tree)
 */
(function () {
  const NEW = '__new__';
  const low = s => String(s || '').trim().toLowerCase();
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const LABEL = { room: 'room', freezer: 'freezer', rack: 'rack', box: 'box' };
  const PH = { room: 'e.g. B2.14', freezer: 'e.g. LN2 tank 2', rack: 'e.g. C', box: 'e.g. 4' };
  const MAX = { room: 50, freezer: 100, rack: 30, box: 30 };

  window.PlacePicker = function (root, tree, opts = {}) {
    const order = ['room', 'freezer', 'rack', 'box'];
    const f = {};
    order.forEach(k => {
      const wrap = root.querySelector(`.pp-field[data-place="${k}"]`);
      wrap.innerHTML = `
        <select class="form-select" aria-label="${LABEL[k]}"></select>
        <span class="pp-text" hidden><input class="form-control" maxlength="${MAX[k]}" placeholder="${PH[k]}" aria-label="New ${LABEL[k]}" autocomplete="off">
          <button type="button" class="pp-back" title="Choose from the saved list">list</button></span>
        <small class="pp-hint" hidden></small>`;
      f[k] = { wrap, sel: wrap.querySelector('select'), text: wrap.querySelector('.pp-text'), inp: wrap.querySelector('input'),
               back: wrap.querySelector('.pp-back'), hint: wrap.querySelector('.pp-hint'), typing: false, name: wrap.dataset.name };
    });
    const required = !!opts.required;

    function list(k, v) {
      if (k === 'room') return tree.rooms.map(n => ({ value: n, label: n }));
      if (k === 'freezer') return tree.freezers.filter(x => low(x.room) === low(v.room)).map(x => ({ value: x.name, label: x.name }));
      if (k === 'rack') return tree.racks.filter(x => low(x.room) === low(v.room) && low(x.freezer) === low(v.freezer))
        .map(x => ({ value: x.name, label: `Rack ${x.name}` }));
      return tree.boxes.filter(x => low(x.room) === low(v.room) && low(x.freezer) === low(v.freezer) && low(x.rack) === low(v.rack))
        .map(x => ({ value: x.box, label: `Box ${x.box} · ${x.rows}×${x.cols}${x.used ? ` · ${x.used} used` : ' · empty'}` }));
    }
    const read = k => f[k].typing ? f[k].inp.value.trim() : (f[k].sel.value === NEW ? '' : f[k].sel.value);
    function values() {
      const v = {}; order.forEach(k => { v[k] = read(k); });
      v.existingBox = tree.boxes.find(x => low(x.room) === low(v.room) && low(x.freezer) === low(v.freezer)
                                       && low(x.rack) === low(v.rack) && low(x.box) === low(v.box)) || null;
      return v;
    }
    function setTyping(k, on) {
      const x = f[k];
      x.typing = on;
      x.sel.hidden = on; x.text.hidden = !on;
      // only the visible control is submitted / required
      x.sel.removeAttribute('name'); x.inp.removeAttribute('name');
      if (x.name) (on ? x.inp : x.sel).setAttribute('name', x.name);
      x.sel.required = required && !on; x.inp.required = required && on;
    }
    // Rebuild the lists below `from`, keeping what was chosen if it still exists
    function refresh(from = 0) {
      const v = values();
      order.slice(from).forEach((k, i) => {
        const idx = from + i, parentOk = idx === 0 || !!v[order[idx - 1]];
        const x = f[k], items = parentOk ? list(k, v) : [];
        const newOnly = k === 'box' && opts.boxMode === 'new';
        x.wrap.classList.toggle('pp-off', !parentOk);
        if (newOnly) {
          setTyping(k, true); x.back.hidden = true;
          x.inp.disabled = !parentOk;
          const taken = items.map(o => o.value);
          x.hint.hidden = !taken.length;
          x.hint.textContent = taken.length ? `Already in this rack: ${taken.join(', ')}` : '';
          return;
        }
        const keep = x.typing ? null : v[k];
        x.sel.innerHTML = `<option value="">${parentOk ? `Choose ${LABEL[k]}…` : `Pick a ${LABEL[order[idx - 1]]} first`}</option>`
          + items.map(o => `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join('')
          + (parentOk ? `<option value="${NEW}">+ New ${LABEL[k]}…</option>` : '');
        x.sel.disabled = !parentOk; x.inp.disabled = !parentOk;
        x.back.hidden = !items.length;
        if (x.typing && (!parentOk || (items.length && !x.inp.value.trim()))) setTyping(k, false);   // back to the list
        if (!x.typing) {
          const hit = items.find(o => low(o.value) === low(keep));
          x.sel.value = hit ? hit.value : '';
          if (parentOk && !items.length && !keep) { setTyping(k, true); }   // empty list: go straight to typing
        }
        x.hint.hidden = true;
      });
    }
    const changed = () => opts.onChange && opts.onChange(values());
    order.forEach((k, i) => {
      const x = f[k];
      x.sel.addEventListener('change', () => {
        if (x.sel.value === NEW) { setTyping(k, true); x.inp.value = ''; x.inp.focus(); }
        refresh(i + 1); changed();
      });
      x.inp.addEventListener('input', () => { refresh(i + 1); changed(); });
      x.back.addEventListener('click', () => { setTyping(k, false); x.inp.value = ''; refresh(i); changed(); x.sel.focus(); });
    });

    function set(v = {}) {
      order.forEach(k => { setTyping(k, false); f[k].inp.value = ''; f[k].sel.innerHTML = ''; });
      order.forEach((k, i) => {
        refresh(i);
        const want = v[k] || '';
        if (!want) return;
        const x = f[k];
        if (x.typing) { x.inp.value = want; return; }
        const hit = [...x.sel.options].find(o => o.value !== NEW && o.value && low(o.value) === low(want));
        if (hit) x.sel.value = hit.value; else { setTyping(k, true); x.inp.value = want; }
      });
      refresh(order.length);
    }
    set({});
    return { values, set, setTree(t) { const v = values(); tree = t; set(v); }, focus() { (f.room.typing ? f.room.inp : f.room.sel).focus(); } };
  };
})();
