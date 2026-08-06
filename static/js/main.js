/* ============================================================
   Cell Vault — main.js  v2
   Smooth entrance animations · ripple · counters · tooltips
   ============================================================ */

/* ── Page entrance ──────────────────────────────────────────── */
document.addEventListener('DOMContentLoaded', function () {
  initPageAnimations();
  initRippleEffect();
  initTooltips();
  initFormValidations();
  initFreezerMap();
  initTabAnimations();
  initCharts();
  initNotificationBell();
  initSearchFocus();
});

/* ── Generic page entrance animations ───────────────────────── */
function initPageAnimations() {
  // Cards (exclude stats-card — those are handled per-page)
  anime({
    targets: '.card:not(.stats-card)',
    opacity: [0, 1],
    translateY: [20, 0],
    delay: anime.stagger(70, { start: 100 }),
    duration: 550,
    easing: 'easeOutExpo'
  });

  // Sidebar items
  anime({
    targets: '.sidebar ul li',
    translateX: [-24, 0],
    opacity: [0, 1],
    delay: anime.stagger(40),
    duration: 480,
    easing: 'easeOutExpo'
  });

  // Table rows (non-collapse)
  anime({
    targets: 'tbody tr:not(.collapse)',
    translateX: [-10, 0],
    opacity: [0, 1],
    delay: anime.stagger(40, { start: 200 }),
    duration: 400,
    easing: 'easeOutQuad'
  });

  // List group items
  anime({
    targets: '.list-group-item',
    translateY: [10, 0],
    opacity: [0, 1],
    delay: anime.stagger(50, { start: 250 }),
    duration: 400,
    easing: 'easeOutQuad'
  });

  // Auth card
  anime({
    targets: '.auth-card',
    scale: [0.92, 1],
    opacity: [0, 1],
    duration: 700,
    easing: 'easeOutExpo'
  });

  // Form groups inside auth
  anime({
    targets: '.auth-body .form-group, .auth-body .mb-3, .auth-body .d-grid',
    translateY: [16, 0],
    opacity: [0, 1],
    delay: anime.stagger(80, { start: 300 }),
    duration: 500,
    easing: 'easeOutQuad'
  });
}

/* ── Ripple effect on buttons ────────────────────────────────── */
function initRippleEffect() {
  document.addEventListener('click', function (e) {
    const btn = e.target.closest('.btn, .quick-access-btn, .stats-card');
    if (!btn) return;

    const rect = btn.getBoundingClientRect();
    const size = Math.max(rect.width, rect.height) * 2;
    const ripple = document.createElement('span');
    ripple.className = 'ripple-effect';
    ripple.style.cssText = `
      width:${size}px; height:${size}px;
      left:${e.clientX - rect.left - size / 2}px;
      top:${e.clientY - rect.top - size / 2}px;
    `;
    btn.style.position = 'relative';
    btn.style.overflow = 'hidden';
    btn.appendChild(ripple);
    ripple.addEventListener('animationend', () => ripple.remove());
  });
}

/* ── Bootstrap tooltips ──────────────────────────────────────── */
function initTooltips() {
  document.querySelectorAll('[data-bs-toggle="tooltip"]').forEach(function (el) {
    new bootstrap.Tooltip(el, { trigger: 'hover' });
  });
}

/* ── Form validation ─────────────────────────────────────────── */
function initFormValidations() {
  document.querySelectorAll('.needs-validation').forEach(function (form) {
    form.addEventListener('submit', function (e) {
      if (!form.checkValidity()) {
        e.preventDefault();
        e.stopPropagation();
        // Shake invalid fields
        anime({
          targets: form.querySelectorAll(':invalid'),
          translateX: [0, -6, 6, -4, 4, 0],
          duration: 420,
          easing: 'easeInOutQuad'
        });
      }
      form.classList.add('was-validated');
    });
  });
}

/* ── Freezer map ─────────────────────────────────────────────── */
function initFreezerMap() {
  document.querySelectorAll('.freezer-cell').forEach(function (cell) {
    cell.addEventListener('click', function () {
      const id = this.dataset.cellLineId;
      if (id) window.location.href = `/cell_line/${id}`;
    });

    cell.addEventListener('mouseenter', function () {
      anime({ targets: this, scale: 1.12, duration: 200, easing: 'easeOutBack' });
    });

    cell.addEventListener('mouseleave', function () {
      anime({ targets: this, scale: 1, duration: 200, easing: 'easeOutQuad' });
    });
  });
}

/* ── Tab switch animations ───────────────────────────────────── */
function initTabAnimations() {
  document.querySelectorAll('.nav-link[data-bs-toggle="tab"]').forEach(function (tab) {
    tab.addEventListener('shown.bs.tab', function (e) {
      const target = document.querySelector(e.target.getAttribute('href'));
      if (!target) return;
      anime({
        targets: target,
        opacity: [0, 1],
        translateY: [10, 0],
        duration: 380,
        easing: 'easeOutQuad'
      });
    });
  });
}

/* ── Chart.js (analytics page) ───────────────────────────────── */
function initCharts() {
  const palette = ['#4f8ef7','#10b981','#f59e0b','#8b5cf6','#ef4444','#06b6d4','#f97316','#ec4899'];
  const chartDefaults = {
    animation: { duration: 900, easing: 'easeOutQuart' },
    plugins: {
      legend: { labels: { font: { family: 'Inter', size: 11, weight: '600' }, usePointStyle: true } }
    }
  };

  // Usage bar chart
  const usageEl = document.getElementById('usageChart');
  if (usageEl) {
    const usageData = JSON.parse(usageEl.dataset.usage || '[]');
    new Chart(usageEl, {
      type: 'bar',
      data: {
        labels: usageData.map(d => d.name),
        datasets: [{
          label: 'Vials Used',
          data: usageData.map(d => d.usage),
          backgroundColor: palette[0],
          borderRadius: 8,
          borderSkipped: false
        }]
      },
      options: {
        ...chartDefaults,
        scales: {
          y: { beginAtZero: true, grid: { color: 'rgba(0,0,0,.05)' } },
          x: { grid: { display: false } }
        }
      }
    });
  }

  // Stock doughnut
  const stockEl = document.getElementById('stockChart');
  if (stockEl) {
    const stockData = JSON.parse(stockEl.dataset.stock || '[]');
    new Chart(stockEl, {
      type: 'doughnut',
      data: {
        labels: stockData.map(d => d.name),
        datasets: [{ data: stockData.map(d => d.stock), backgroundColor: palette, borderColor: '#fff', borderWidth: 3, hoverOffset: 8 }]
      },
      options: { ...chartDefaults, cutout: '60%' }
    });
  }

  // Contamination pie
  const contEl = document.getElementById('contaminationChart');
  if (contEl) {
    const contData = JSON.parse(contEl.dataset.contamination || '{}');
    new Chart(contEl, {
      type: 'pie',
      data: {
        labels: ['Positive', 'Negative', 'Not Tested'],
        datasets: [{ data: [contData.positive || 0, contData.negative || 0, contData.not_tested || 0], backgroundColor: ['#ef4444','#10b981','#f59e0b'], borderColor: '#fff', borderWidth: 3 }]
      },
      options: { ...chartDefaults }
    });
  }
}

/* ── Notification bell wiggle ────────────────────────────────── */
function initNotificationBell() {
  const bell = document.querySelector('.notification-bell, [data-bell]');
  if (!bell) return;

  const wiggle = () => {
    anime({
      targets: bell,
      rotate: [0, -18, 16, -12, 10, -6, 0],
      duration: 600,
      easing: 'easeInOutSine'
    });
  };

  bell.addEventListener('mouseenter', wiggle);
}

/* ── Search bar focus ring ───────────────────────────────────── */
function initSearchFocus() {
  const input = document.querySelector('.search-container input');
  if (!input) return;

  input.addEventListener('focus', function () {
    anime({ targets: '.search-container .input-group', scale: [1, 1.015], duration: 200, easing: 'easeOutQuad' });
  });

  input.addEventListener('blur', function () {
    anime({ targets: '.search-container .input-group', scale: 1, duration: 200, easing: 'easeOutQuad' });
  });
}

/* ── Loading overlay helpers ─────────────────────────────────── */
function showLoading() {
  const el = document.createElement('div');
  el.className = 'loading-container';
  el.id = 'cv-loading';
  el.innerHTML = '<div class="loading-spinner"></div>';
  document.body.appendChild(el);
}

function hideLoading() {
  const el = document.getElementById('cv-loading');
  if (el) {
    anime({
      targets: el,
      opacity: [1, 0],
      duration: 250,
      easing: 'easeOutQuad',
      complete: () => el.remove()
    });
  }
}

/* ── QR Code helper ──────────────────────────────────────────── */
function generateQRCode(elementId, data) {
  const el = document.getElementById(elementId);
  if (el && typeof QRCode !== 'undefined') {
    new QRCode(el, { text: data, width: 128, height: 128, colorDark: '#0f172a', colorLight: '#ffffff', correctLevel: QRCode.CorrectLevel.H });
  }
}
