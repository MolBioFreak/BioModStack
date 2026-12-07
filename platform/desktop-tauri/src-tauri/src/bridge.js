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
  });

  Object.defineProperty(window, 'biomodstack', {
    value: bridge,
    writable: false,
    configurable: true,
    enumerable: true,
  });
})();
