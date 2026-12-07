// H4CK3R T4M4G0TCH1 informational site — tiny progressive enhancements.
(function () {
  'use strict';

  var picker = document.getElementById('themePicker');
  var mock = document.getElementById('themeMock');
  var themes = ['phosphor', 'cyberpunk', 'ice', 'flipper', '2077',
                'blueprint', 'bioluminescence'];

  function applyTheme(name) {
    if (themes.indexOf(name) === -1) return;
    themes.forEach(function (t) { mock.classList.remove('theme-' + t); });
    mock.classList.add('theme-' + name);
    if (picker) {
      Array.prototype.forEach.call(picker.querySelectorAll('button'), function (b) {
        b.classList.toggle('active', b.getAttribute('data-theme') === name);
      });
    }
  }

  if (picker && mock) {
    Array.prototype.forEach.call(picker.querySelectorAll('button[data-theme]'), function (btn) {
      btn.addEventListener('click', function () { applyTheme(btn.getAttribute('data-theme')); });
    });
  }

  Array.prototype.forEach.call(document.querySelectorAll('.copy'), function (btn) {
    btn.addEventListener('click', function () {
      var code = btn.parentElement && btn.parentElement.querySelector('code');
      if (!code) return;
      var text = code.textContent.trim();
      var done = function () {
        var old = btn.textContent;
        btn.textContent = 'скопировано';
        setTimeout(function () { btn.textContent = old; }, 1400);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, function () {});
      } else {
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand('copy'); done(); } catch (e) {}
        document.body.removeChild(ta);
      }
    });
  });
})();
