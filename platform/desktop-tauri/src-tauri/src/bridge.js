(function () {
  if (window.biomodstack && window.biomodstack.shell === 'tauri-v2') {
    return;
  }

  function invoke(command, args) {
    var internals = window.__TAURI_INTERNALS__;
    if (!internals || typeof internals.invoke !== 'function') {
      return Promise.reject(new Error('Tauri IPC runtime unavailable for this origin'));
    }
    return internals.invoke(command, args || {});
  }

  // --- Lazy Midnight Find-in-Page overlay (zero DOM overhead until invoked) ---
  var findBarEl = null;
  var findInputEl = null;
  var findStatusEl = null;
  var lastFindToggleAt = 0;

  function ensureFindBar() {
    if (findBarEl && findBarEl.isConnected) {
      return findBarEl;
    }
    if (!document.body) {
      return null;
    }

    var bar = document.createElement('div');
    bar.id = 'bms-find-bar';
    bar.setAttribute('role', 'search');
    bar.setAttribute('aria-label', 'Find in page');
    bar.style.cssText = [
      'position:fixed',
      'top:12px',
      'right:16px',
      'z-index:2147483647',
      'display:none',
      'align-items:center',
      'gap:6px',
      'padding:6px 8px',
      'background:#121b30',
      'color:#eef4ff',
      'border:1px solid #263757',
      'border-radius:12px',
      'box-shadow:0 14px 36px rgba(0,0,0,0.55)',
      'font-family:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif',
      'font-size:13px',
      'user-select:none',
    ].join(';');

    var input = document.createElement('input');
    input.type = 'search';
    input.placeholder = 'Find in page\u2026';
    input.setAttribute('aria-label', 'Search text');
    input.autocomplete = 'off';
    input.spellcheck = false;
    input.style.cssText = [
      'width:220px',
      'background:#0b1020',
      'color:#eef4ff',
      'border:1px solid #263757',
      'border-radius:8px',
      'padding:5px 9px',
      'font-size:13px',
      'outline:none',
    ].join(';');
    input.addEventListener('focus', function () {
      input.style.borderColor = '#38bdf8';
    });
    input.addEventListener('blur', function () {
      input.style.borderColor = '#263757';
    });

    var status = document.createElement('span');
    status.style.cssText = [
      'font-size:11px',
      'color:#98a8c7',
      'min-width:54px',
      'text-align:center',
      'white-space:nowrap',
    ].join(';');

    function makeBtn(label, title, onClick) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = label;
      btn.title = title;
      btn.setAttribute('aria-label', title);
      btn.style.cssText = [
        'appearance:none',
        'background:#1a2744',
        'color:#eef4ff',
        'border:1px solid #263757',
        'border-radius:7px',
        'padding:4px 8px',
        'font-size:12px',
        'line-height:1.2',
        'cursor:pointer',
      ].join(';');
      btn.addEventListener('click', onClick);
      return btn;
    }

    var prevBtn = makeBtn('\u25b2', 'Previous match (Shift+Enter)', function () {
      runFind(true, false);
    });
    var nextBtn = makeBtn('\u25bc', 'Next match (Enter)', function () {
      runFind(false, false);
    });
    var closeBtn = makeBtn('\u2715', 'Close (Escape)', function () {
      closeFindBar();
    });

    input.addEventListener('input', function () {
      runFind(false, true);
    });
    input.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        runFind(Boolean(ev.shiftKey), false);
      } else if (ev.key === 'Escape') {
        ev.preventDefault();
        closeFindBar();
      }
    });

    bar.appendChild(input);
    bar.appendChild(status);
    bar.appendChild(prevBtn);
    bar.appendChild(nextBtn);
    bar.appendChild(closeBtn);
    document.body.appendChild(bar);

    findBarEl = bar;
    findInputEl = input;
    findStatusEl = status;
    return bar;
  }

  function runFind(backwards, incremental) {
    if (!findInputEl) {
      return false;
    }
    var query = findInputEl.value;
    if (!query) {
      if (findStatusEl) {
        findStatusEl.textContent = '';
      }
      return false;
    }
    if (incremental && typeof window.getSelection === 'function') {
      try {
        var sel = window.getSelection();
        if (sel && sel.rangeCount > 0 && !sel.isCollapsed) {
          sel.collapseToStart();
        }
      } catch (_) {}
    }
    var found = false;
    if (typeof window.find === 'function') {
      try {
        found = Boolean(window.find(query, false, Boolean(backwards), true, false, false, false));
      } catch (_) {
        found = false;
      }
    }
    if (findStatusEl) {
      findStatusEl.textContent = found ? '' : 'No match';
      findStatusEl.style.color = found ? '#98a8c7' : '#f87171';
    }
    try {
      findInputEl.focus({ preventScroll: true });
    } catch (_) {
      findInputEl.focus();
    }
    return found;
  }

  function openFindBar() {
    var bar = ensureFindBar();
    if (!bar || !findInputEl) {
      return false;
    }
    bar.style.display = 'flex';
    findInputEl.focus();
    findInputEl.select();
    return true;
  }

  function closeFindBar() {
    if (!findBarEl) {
      return false;
    }
    findBarEl.style.display = 'none';
    if (findStatusEl) {
      findStatusEl.textContent = '';
    }
    return false;
  }

  function isFindBarVisible() {
    return Boolean(findBarEl && findBarEl.isConnected && findBarEl.style.display !== 'none');
  }

  function toggleFindBar() {
    var now = Date.now();
    if (now - lastFindToggleAt < 100) {
      return isFindBarVisible();
    }
    lastFindToggleAt = now;
    if (isFindBarVisible()) {
      return closeFindBar();
    }
    return openFindBar();
  }

  window.__bmsToggleFindBar = toggleFindBar;

  window.addEventListener('keydown', function (ev) {
    if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && ev.key && ev.key.toLowerCase() === 'f') {
      ev.preventDefault();
      if (isFindBarVisible() && findInputEl && document.activeElement !== findInputEl) {
        findInputEl.focus();
        findInputEl.select();
      } else {
        toggleFindBar();
      }
    } else if (ev.key === 'Escape' && isFindBarVisible()) {
      ev.preventDefault();
      closeFindBar();
    }
  });

  // --- Public frozen window.biomodstack desktop bridge ---
  var bridge = Object.freeze({
    shell: 'tauri-v2',
    getShellContext: function () {
      return invoke('bms_get_shell_context');
    },
    switchRuntime: function (runtimeMode) {
      return invoke('bms_switch_runtime', { runtimeMode: runtimeMode });
    },
    startRuntimeTarget: function (target) {
      return invoke('bms_start_runtime_target', { target: target });
    },
    serviceStatus: function (runtimeMode) {
      return invoke('bms_service_status', { runtimeMode: runtimeMode || null });
    },
    serviceAction: function (action, runtimeMode) {
      return invoke('bms_service_action', { action: action, runtimeMode: runtimeMode || null });
    },
    toolsStatus: function () {
      return invoke('bms_tools_status');
    },
    runBackup: function (action) {
      return invoke('bms_run_backup', { action: action });
    },
    openControlPanel: function (runtimeMode) {
      return invoke('bms_open_control_panel', { runtimeMode: runtimeMode || null });
    },
    openInBrowser: function (url) {
      return invoke('bms_open_in_browser', { url: url || null });
    },
    openResultsDir: function () {
      return invoke('bms_open_results_dir');
    },
    openLogsDir: function () {
      return invoke('bms_open_logs_dir');
    },
    openDownloadsDir: function () {
      return invoke('bms_open_downloads_dir');
    },
    revealPath: function (path) {
      return invoke('bms_reveal_path', { path: path });
    },
    pickLocalPaths: function (options) {
      return invoke('bms_pick_local_paths', { options: options || {} });
    },
    notify: function (title, body) {
      return invoke('bms_notify', { title: title, body: body });
    },
    setZoom: function (factor) {
      return invoke('bms_set_zoom', { factor: factor });
    },
    getZoom: function () {
      return invoke('bms_get_zoom');
    },
    recordRoute: function (route) {
      return invoke('bms_record_route', { route: route });
    },
    toggleFindBar: function () {
      return toggleFindBar();
    },
  });

  Object.defineProperty(window, 'biomodstack', {
    value: bridge,
    writable: false,
    configurable: true,
    enumerable: true,
  });

  // --- Lightweight debounced route tracking on loopback BMS pages (skip tauri:// fallback) ---
  var routeTimer = null;
  var lastRecordedRoute = null;

  function isTrackableLoopbackPage() {
    var loc = window.location;
    if (!loc) {
      return false;
    }
    if (loc.protocol !== 'http:' && loc.protocol !== 'https:') {
      return false;
    }
    var host = (loc.hostname || '').toLowerCase();
    return host === '127.0.0.1' || host === 'localhost' || host === '::1' || host === '[::1]';
  }

  function currentRelativeRoute() {
    var loc = window.location;
    return (loc.pathname || '/') + (loc.search || '') + (loc.hash || '');
  }

  function scheduleRouteRecord() {
    if (!isTrackableLoopbackPage()) {
      return;
    }
    if (routeTimer !== null) {
      clearTimeout(routeTimer);
    }
    routeTimer = setTimeout(function () {
      routeTimer = null;
      if (!isTrackableLoopbackPage()) {
        return;
      }
      var route = currentRelativeRoute();
      if (!route || route === lastRecordedRoute || route.length > 512 || route.indexOf('//') !== -1) {
        return;
      }
      lastRecordedRoute = route;
      bridge.recordRoute(route).catch(function () {});
    }, 250);
  }

  if (isTrackableLoopbackPage()) {
    window.addEventListener('popstate', scheduleRouteRecord);
    window.addEventListener('hashchange', scheduleRouteRecord);
    if (window.history) {
      ['pushState', 'replaceState'].forEach(function (methodName) {
        var original = window.history[methodName];
        if (typeof original === 'function') {
          window.history[methodName] = function () {
            var result = original.apply(this, arguments);
            scheduleRouteRecord();
            return result;
          };
        }
      });
    }
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', scheduleRouteRecord, { once: true });
    } else {
      scheduleRouteRecord();
    }
  }
})();
