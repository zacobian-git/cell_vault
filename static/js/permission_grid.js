/* Role presets + group toggles for templates/team/_permission_grid.html */
(function () {
  'use strict';
  document.querySelectorAll('.perm-editor').forEach(function (ed) {
    var defaults = {};
    try { defaults = JSON.parse(ed.dataset.roleDefaults || '{}'); } catch (e) {}
    var boxes = Array.prototype.slice.call(ed.querySelectorAll('input[name="perm"]'));
    var radios = Array.prototype.slice.call(ed.querySelectorAll('.perm-roles input[type="radio"]'));
    var count = ed.querySelector('.perm-count');
    var custom = ed.querySelector('.perm-custom');

    function roleId() { var r = radios.filter(function (x) { return x.checked; })[0]; return r ? r.value : null; }
    function preset() { return defaults[roleId()] || []; }

    function refresh() {
      var on = boxes.filter(function (b) { return b.checked; }).map(function (b) { return b.value; });
      count.textContent = on.length + ' of ' + boxes.length;
      var p = preset().slice().sort().join(','), now = on.slice().sort().join(',');
      custom.hidden = !roleId() || p === now;
      ed.querySelectorAll('.perm-group').forEach(function (g) {
        var items = g.querySelectorAll('input[name="perm"]');
        var n = g.querySelectorAll('input[name="perm"]:checked').length;
        var t = g.querySelector('[data-group-toggle]');
        t.checked = n === items.length;
        t.indeterminate = n > 0 && n < items.length;
        g.classList.toggle('none', n === 0);
      });
    }
    function apply(list) { boxes.forEach(function (b) { b.checked = list.indexOf(b.value) !== -1; }); refresh(); }

    radios.forEach(function (r) { r.addEventListener('change', function () { apply(preset()); }); });
    boxes.forEach(function (b) { b.addEventListener('change', refresh); });
    ed.querySelectorAll('[data-group-toggle]').forEach(function (t) {
      t.addEventListener('change', function () {
        t.closest('.perm-group').querySelectorAll('input[name="perm"]').forEach(function (b) { b.checked = t.checked; });
        refresh();
      });
    });
    var reset = ed.querySelector('[data-perm-reset]');
    if (reset) reset.addEventListener('click', function () { apply(preset()); });
    ed.querySelectorAll('[data-perm-all]').forEach(function (btn) {
      btn.addEventListener('click', function () { boxes.forEach(function (b) { b.checked = btn.dataset.permAll === '1'; }); refresh(); });
    });
    refresh();
  });
})();
