/* Password fields: show/hide toggle on every password input, plus a strength
 * meter on new-password inputs and a match check on confirm inputs.
 *
 *   <input type="password" autocomplete="new-password">        -> meter
 *   <input type="password" autocomplete="new-password" name="confirm_...">  -> match check
 *
 * The "acceptable" rule mirrors core/forms.py password_problem():
 * at least 8 characters with a letter and a number.
 */
(function () {
  'use strict';

  var LEVELS = [
    { label: 'Too short', cls: 'pw-0' },
    { label: 'Weak', cls: 'pw-1' },
    { label: 'Fair', cls: 'pw-2' },
    { label: 'Good', cls: 'pw-3' },
    { label: 'Strong', cls: 'pw-4' }
  ];
  var COMMON = /^(password|passw0rd|12345678|123456789|qwerty|letmein|welcome|admin|iloveyou|abc12345|cellvault)/i;

  function checks(pw) {
    return {
      length: pw.length >= 8,
      letter: /[A-Za-z]/.test(pw),
      number: /\d/.test(pw),
      extra: (/[a-z]/.test(pw) && /[A-Z]/.test(pw)) || /[^A-Za-z0-9]/.test(pw)
    };
  }

  function score(pw) {
    if (!pw) return -1;
    var c = checks(pw);
    if (!c.length) return 0;
    if (COMMON.test(pw)) return 1;
    var s = 1;
    if (c.letter && c.number) s++;
    if (c.extra) s++;
    if (pw.length >= 12 && s >= 3) s++;
    if (/^(.)\1+$/.test(pw)) s = 1;               // "aaaaaaaa"
    return Math.min(s, 4);
  }

  function addToggle(input) {
    if (input.dataset.pwToggle) return;
    input.dataset.pwToggle = '1';
    var wrap = document.createElement('div');
    wrap.className = 'pw-wrap';
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'pw-toggle';
    btn.setAttribute('aria-label', 'Show password');
    btn.setAttribute('aria-pressed', 'false');
    btn.innerHTML = '<i class="fa-regular fa-eye" aria-hidden="true"></i>';
    btn.addEventListener('click', function () {
      var show = input.type === 'password';
      input.type = show ? 'text' : 'password';
      btn.setAttribute('aria-pressed', show ? 'true' : 'false');
      btn.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
      btn.innerHTML = '<i class="fa-regular ' + (show ? 'fa-eye-slash' : 'fa-eye') + '" aria-hidden="true"></i>';
      input.focus();
    });
    wrap.appendChild(btn);
    // invalid-feedback must stay a sibling of the input for Bootstrap to show it
    var fb = wrap.nextElementSibling;
    if (fb && fb.classList.contains('invalid-feedback')) wrap.appendChild(fb);
  }

  function addMeter(input) {
    var box = document.createElement('div');
    box.className = 'pw-meter';
    box.setAttribute('aria-live', 'polite');
    box.innerHTML =
      '<div class="pw-bars" aria-hidden="true"><span></span><span></span><span></span><span></span></div>' +
      '<div class="pw-status"><span class="pw-label">Password strength</span></div>' +
      '<ul class="pw-rules">' +
      '<li data-rule="length">8+ characters</li>' +
      '<li data-rule="letter">a letter</li>' +
      '<li data-rule="number">a number</li>' +
      '<li data-rule="extra">upper &amp; lower case or a symbol</li>' +
      '</ul>';
    input.closest('.pw-wrap').insertAdjacentElement('afterend', box);
    var label = box.querySelector('.pw-label');

    function update() {
      var pw = input.value, s = score(pw), c = checks(pw);
      box.className = 'pw-meter' + (s >= 0 ? ' ' + LEVELS[s].cls : '');
      label.textContent = s < 0 ? 'Password strength' : 'Strength: ' + LEVELS[s].label;
      Object.keys(c).forEach(function (k) {
        box.querySelector('[data-rule="' + k + '"]').classList.toggle('ok', c[k]);
      });
    }
    input.addEventListener('input', update);
    update();
    return input;
  }

  function addMatch(confirm, source) {
    var note = document.createElement('div');
    note.className = 'pw-match';
    note.setAttribute('aria-live', 'polite');
    confirm.closest('.pw-wrap').insertAdjacentElement('afterend', note);
    function update() {
      if (!confirm.value) { note.textContent = ''; note.className = 'pw-match'; return; }
      var ok = confirm.value === source.value;
      note.className = 'pw-match ' + (ok ? 'ok' : 'bad');
      note.innerHTML = ok ? '<i class="fa-solid fa-check"></i> Passwords match'
                          : '<i class="fa-solid fa-xmark"></i> Passwords don’t match yet';
    }
    confirm.addEventListener('input', update);
    source.addEventListener('input', update);
    update();
  }

  function init(root) {
    var inputs = (root || document).querySelectorAll('input[type="password"]');
    inputs.forEach(addToggle);
    var lastNew = null;
    inputs.forEach(function (input) {
      if (input.getAttribute('autocomplete') !== 'new-password' || input.dataset.pwMeter) return;
      input.dataset.pwMeter = '1';
      var isConfirm = /confirm/i.test(input.name || input.id || '');
      if (isConfirm && lastNew && lastNew.form === input.form) addMatch(input, lastNew);
      else lastNew = addMeter(input);
    });
  }

  window.CVPassword = { init: init, score: score };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function () { init(); });
  else init();
})();
