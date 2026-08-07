/* Theme toggle and the chart hover layer.
 *
 * No framework and no build step: the pages are server-rendered, so the only
 * client-side jobs are remembering the theme and showing a tooltip on hover.
 */

(function () {
  'use strict';

  /* ------------------------------------------------------------- theming */

  var root = document.documentElement;

  function currentTheme() {
    var explicit = root.getAttribute('data-theme');
    if (explicit) { return explicit; }
    return window.matchMedia('(prefers-color-scheme: dark)').matches
      ? 'dark' : 'light';
  }

  function labelToggles() {
    var next = currentTheme() === 'dark' ? 'light' : 'dark';
    document.querySelectorAll('[data-theme-label]').forEach(function (node) {
      node.textContent = next === 'dark' ? 'Dark theme' : 'Light theme';
    });
    document.querySelectorAll('[data-theme-toggle]').forEach(function (node) {
      node.setAttribute('title', 'Switch to ' + next + ' theme');
    });
  }

  document.querySelectorAll('[data-theme-toggle]').forEach(function (button) {
    button.addEventListener('click', function () {
      var next = currentTheme() === 'dark' ? 'light' : 'dark';
      root.setAttribute('data-theme', next);
      try { localStorage.setItem('theme', next); } catch (e) { /* private mode */ }
      labelToggles();
    });
  });
  labelToggles();

  /* -------------------------------------------------------- chart tooltip */

  var tooltip = null;

  function ensureTooltip() {
    if (tooltip) { return tooltip; }
    tooltip = document.createElement('div');
    tooltip.className = 'chart-tooltip';
    tooltip.setAttribute('role', 'status');
    tooltip.setAttribute('aria-live', 'polite');
    document.body.appendChild(tooltip);
    return tooltip;
  }

  function showTooltip(target, event) {
    var node = ensureTooltip();
    var rows = '';
    var income = target.getAttribute('data-income');
    var expense = target.getAttribute('data-expense');
    var net = target.getAttribute('data-net');
    var value = target.getAttribute('data-value');

    if (income !== null) {
      rows += '<div class="tt-row"><span><i class="swatch dot-income"' +
        ' style="display:inline-block"></i> Income</span><span>' +
        income + '</span></div>';
    }
    if (expense !== null) {
      rows += '<div class="tt-row"><span><i class="swatch dot-expense"' +
        ' style="display:inline-block"></i> Expense</span><span>' +
        expense + '</span></div>';
    }
    if (net !== null) {
      rows += '<div class="tt-row tt-net"><span>Net</span><span>' +
        net + '</span></div>';
    }
    if (value !== null) {
      rows += '<div class="tt-row"><span>Total</span><span>' + value + '</span></div>';
    }
    // The rupiah equivalent, when the mark carries one.
    var sub = target.getAttribute('data-sub');
    if (sub) {
      rows += '<div class="tt-row"><span class="muted">in rupiah</span><span>' +
        sub + '</span></div>';
    }

    node.innerHTML =
      '<div class="tt-title">' + (target.getAttribute('data-label') || '') +
      '</div>' + rows;

    position(node, target, event);
    node.setAttribute('data-visible', 'true');
  }

  function position(node, target, event) {
    var box = target.getBoundingClientRect();
    // Anchor to the pointer horizontally but to the mark vertically, so the
    // tooltip tracks the cursor without drifting off the column it describes.
    var x = event && event.clientX ? event.clientX : box.left + box.width / 2;
    var y = box.top;

    node.style.left = '0px';
    node.style.top = '0px';
    var size = node.getBoundingClientRect();
    var half = size.width / 2;
    // Keep it on screen: an 8px margin from either edge.
    x = Math.min(Math.max(x, half + 8), window.innerWidth - half - 8);
    // If there is no room above the mark, flip below it.
    var above = y - size.height - 10 > 0;
    node.style.transform = above
      ? 'translate(-50%, -100%)'
      : 'translate(-50%, 0)';
    node.style.left = x + 'px';
    node.style.top = (above ? y - 8 : box.bottom + 8) + 'px';
  }

  function hideTooltip() {
    if (tooltip) { tooltip.setAttribute('data-visible', 'false'); }
  }

  function bind(selector) {
    document.querySelectorAll(selector).forEach(function (target) {
      target.addEventListener('mouseenter', function (event) {
        showTooltip(target, event);
      });
      target.addEventListener('mousemove', function (event) {
        if (tooltip && tooltip.getAttribute('data-visible') === 'true') {
          position(tooltip, target, event);
        }
      });
      target.addEventListener('mouseleave', hideTooltip);
      // Keyboard users get the same information: the marks are focusable.
      target.addEventListener('focus', function () { showTooltip(target, null); });
      target.addEventListener('blur', hideTooltip);
    });
  }

  bind('[data-chart-hover]');

  /* ---------------------------------------------- donut legend <-> slice */

  // An arc and its legend row are the same category shown twice, so pointing
  // at either has to light up both -- otherwise reading a value off the list
  // means hunting for its wedge by colour alone.

  document.querySelectorAll('[data-donut]').forEach(function (group) {
    function setActive(index) {
      group.querySelectorAll('[data-slice-index]').forEach(function (node) {
        if (index !== null && node.getAttribute('data-slice-index') === index) {
          node.setAttribute('data-active', '');
        } else {
          node.removeAttribute('data-active');
        }
      });
      if (index === null) {
        group.removeAttribute('data-active');
      } else {
        group.setAttribute('data-active', index);
      }
    }

    group.addEventListener('pointerover', function (event) {
      var node = event.target.closest('[data-slice-index]');
      if (node) { setActive(node.getAttribute('data-slice-index')); }
    });
    group.addEventListener('pointerleave', function () { setActive(null); });
    group.addEventListener('focusin', function (event) {
      var node = event.target.closest('[data-slice-index]');
      if (node) { setActive(node.getAttribute('data-slice-index')); }
    });
    group.addEventListener('focusout', function () { setActive(null); });
  });

  // On a touch screen there is no hover, and a tooltip that latches open under
  // a finger is worse than none, so it is dismissed on the next tap outside.
  document.addEventListener('touchstart', function (event) {
    if (!event.target.closest('[data-chart-hover]')) { hideTooltip(); }
  }, { passive: true });

  window.addEventListener('scroll', hideTooltip, { passive: true });
  window.addEventListener('resize', hideTooltip);

  /* ------------------------------------------------- live rupiah conversion */

  // The amount field takes Australian dollars; this shows what that is in
  // rupiah while it is being typed, so the figure is confirmed before saving
  // rather than after. The hint element is created here rather than in the
  // template so no form has to remember to include it.

  var fxRate = parseFloat(document.body.getAttribute('data-fx-rate'));

  function formatRupiah(value) {
    // Indonesian grouping: dots every three digits, whole rupiah only.
    var whole = Math.round(Math.abs(value));
    return (value < 0 ? '-Rp ' : 'Rp ') +
      whole.toString().replace(/\B(?=(\d{3})+(?!\d))/g, '.');
  }

  function readAmount(raw) {
    // Mirrors parse_aud on the server: commas group, a dot is the decimal
    // point. Anything else is treated as "not a number yet" and shows nothing,
    // because a hint that guesses at half-typed input is worse than no hint.
    var text = raw.replace(/[A$\s ,]/g, '');
    if (!text || !/^\d*\.?\d*$/.test(text)) { return null; }
    var value = parseFloat(text);
    return isNaN(value) ? null : value;
  }

  if (fxRate > 0) {
    document.querySelectorAll('[data-fx-amount]').forEach(function (input) {
      var hint = document.createElement('div');
      hint.className = 'fx-hint';
      hint.setAttribute('aria-live', 'polite');
      input.insertAdjacentElement('afterend', hint);

      function update() {
        var value = readAmount(input.value);
        hint.textContent = value === null || value === 0
          ? '' : '≈ ' + formatRupiah(value * fxRate);
      }
      input.addEventListener('input', update);
      update();
    });
  }

  /* ------------------------------------------------------- receipt scanning */

  // Photograph a receipt, send it to be read, and fill the form below with
  // what came back. Nothing here saves anything: the ordinary form POST is
  // still what writes the transaction, so a scan is a typing shortcut and not
  // a second way for money to reach the database.
  //
  // The block starts hidden in the template and is revealed here, so a browser
  // without JavaScript is never shown a button that cannot do anything.

  // The reader's high-resolution tier. Receipts are small print, and this is
  // where the accuracy is; halving it would halve the per-scan cost and lose
  // totals on faint thermal paper.
  var SCAN_MAX_EDGE = 2576;

  (function () {
    var panel = document.querySelector('[data-receipt-scan]');
    if (!panel) { return; }

    var input = panel.querySelector('[data-scan-input]');
    var button = panel.querySelector('[data-scan-button]');
    var label = panel.querySelector('[data-scan-label]');
    var errorBox = panel.querySelector('[data-scan-error]');
    var errorText = panel.querySelector('[data-scan-error-text]');
    var result = panel.querySelector('[data-scan-result]');
    var thumb = panel.querySelector('[data-scan-thumb]');
    var form = document.querySelector('.form-grid');
    if (!input || !button || !form) { return; }

    panel.hidden = false;
    // Linked to as /transactions/new/#scan from the transaction list. The
    // camera cannot be opened without a tap, so the button is focused rather
    // than clicked -- browsers block a programmatic file dialog, and pretending
    // otherwise would just look broken.
    if (window.location.hash === '#scan') { button.focus(); }

    var objectUrl = null;

    function setBusy(busy) {
      button.disabled = busy;
      label.textContent = busy ? 'Reading the receipt…' : 'Scan a receipt';
      button.setAttribute('aria-busy', busy ? 'true' : 'false');
    }

    function showError(message) {
      errorText.textContent = message;
      errorBox.hidden = false;
      result.hidden = true;
    }

    // Downscale in the browser rather than shipping a 4MB phone photo over
    // mobile data. Modern browsers apply EXIF orientation when the image
    // loads, so a sideways photo is drawn upright here too.
    function prepare() {
      return new Promise(function (resolve, reject) {
        var image = new Image();
        image.onload = function () {
          var scale = Math.min(1, SCAN_MAX_EDGE / Math.max(image.width, image.height));
          var canvas = document.createElement('canvas');
          canvas.width = Math.round(image.width * scale);
          canvas.height = Math.round(image.height * scale);
          canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
          canvas.toBlob(function (blob) {
            if (blob) { resolve(blob); } else { reject(); }
          }, 'image/jpeg', 0.85);
        };
        image.onerror = reject;
        image.src = objectUrl;
      });
    }

    // Only ever fills a field the user has left alone. A second scan, or a
    // scan after a correction, must not silently discard what they typed.
    function fillIfBlank(field, value) {
      if (!field || !value) { return; }
      if (field.value && field.value.trim() !== '') { return; }
      field.value = value;
    }

    function apply(data) {
      fillIfBlank(form.querySelector('#id_amount'), data.amount);
      fillIfBlank(form.querySelector('#id_date'), data.date);
      fillIfBlank(form.querySelector('#id_note'), data.note);

      var category = form.querySelector('#id_category');
      if (category && data.category_id && !category.value) {
        category.value = String(data.category_id);
      }

      // The amount field drives the live rupiah hint, which listens on input.
      var amount = form.querySelector('#id_amount');
      if (amount) { amount.dispatchEvent(new Event('input', { bubbles: true })); }

      panel.querySelector('[data-scan-merchant]').textContent = data.merchant || 'Receipt';
      panel.querySelector('[data-scan-amount]').textContent = data.amount_text || '';

      // A converted figure the reader cannot see is a conversion they cannot
      // check, so the printed rupiah total is shown beside the dollars.
      var original = panel.querySelector('[data-scan-original]');
      original.hidden = !data.original;
      original.textContent = data.original ? 'Receipt shows ' + data.original : '';

      panel.querySelector('[data-scan-unsure]').hidden = data.confident;

      errorBox.hidden = true;
      result.hidden = false;
    }

    button.addEventListener('click', function () { input.click(); });

    input.addEventListener('change', function () {
      var file = input.files && input.files[0];
      if (!file) { return; }

      if (objectUrl) { URL.revokeObjectURL(objectUrl); }
      objectUrl = URL.createObjectURL(file);
      thumb.src = objectUrl;

      var token = form.querySelector('[name=csrfmiddlewaretoken]');
      setBusy(true);
      errorBox.hidden = true;

      prepare().then(function (blob) {
        var body = new FormData();
        body.append('image', blob, 'receipt.jpg');
        return fetch('/transactions/scan/', {
          method: 'POST',
          body: body,
          headers: token ? { 'X-CSRFToken': token.value } : {},
          credentials: 'same-origin'
        });
      }).then(function (response) {
        // Every reply is JSON, including the failures -- the status code says
        // whose fault it was, the body says what to tell the reader.
        return response.json();
      }).then(function (data) {
        if (data && data.ok) { apply(data); } else {
          showError((data && data.error) || 'Could not read that receipt.');
        }
      }).catch(function () {
        showError('Could not read that receipt. Check your connection and try again.');
      }).then(function () {
        setBusy(false);
        // Let the same photo be picked again after a failure.
        input.value = '';
      });
    });
  })();

  /* --------------------------------------------------- auto-submit filters */

  // Filter dropdowns apply immediately rather than needing a separate Apply
  // press -- one less tap on a phone.
  document.querySelectorAll('[data-autosubmit]').forEach(function (field) {
    field.addEventListener('change', function () {
      var form = field.closest('form');
      if (form) { form.requestSubmit ? form.requestSubmit() : form.submit(); }
    });
  });
})();
