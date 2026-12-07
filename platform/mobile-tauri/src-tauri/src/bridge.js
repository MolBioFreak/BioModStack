(function () {
  if (
    window.__BMS_TAURI_MOBILE__ === true
    && window.cordova
    && window.cordova.version === 'tauri-2'
  ) {
    return;
  }

  function invoke(command, args) {
    var internals = window.__TAURI_INTERNALS__;
    if (!internals || typeof internals.invoke !== 'function') {
      return Promise.reject(new Error('Tauri IPC runtime unavailable for this origin'));
    }
    return internals.invoke(command, args || {});
  }

  var bmsUiBundle = Object.freeze({
    getStatus: function () {
      return invoke('bms_ui_bundle_status');
    },
    installBundle: function (descriptor, files) {
      return invoke('bms_ui_bundle_install', {
        descriptor: descriptor && typeof descriptor === 'object' ? descriptor : {},
        files: Array.isArray(files) ? files : [],
      });
    },
    clearBundle: function () {
      return invoke('bms_ui_bundle_clear');
    },
  });

  function dispatchExec(service, action, args) {
    if (service !== 'BmsUiBundle') {
      return Promise.reject(new Error('Unsupported Cordova service: ' + String(service)));
    }
    var list = Array.isArray(args) ? args : [];
    if (action === 'getStatus') {
      return bmsUiBundle.getStatus();
    }
    if (action === 'installBundle') {
      return bmsUiBundle.installBundle(list[0], list[1]);
    }
    if (action === 'clearBundle') {
      return bmsUiBundle.clearBundle();
    }
    return Promise.reject(new Error('Unsupported BmsUiBundle action: ' + String(action)));
  }

  var cordovaBridge = Object.freeze({
    platformId: 'android',
    version: 'tauri-2',
    plugins: Object.freeze({
      bmsUiBundle: bmsUiBundle,
    }),
    exec: function (success, error, service, action, args) {
      dispatchExec(service, action, args).then(
        function (result) {
          if (typeof success === 'function') {
            success(result);
          }
        },
        function (err) {
          if (typeof error === 'function') {
            error(err && err.message ? err.message : String(err));
          }
        },
      );
    },
  });

  window.__BMS_TAURI_MOBILE__ = true;
  window.cordova = cordovaBridge;

  if (typeof document !== 'undefined') {
    var deviceReadyFired = false;
    var originalAddEventListener = document.addEventListener.bind(document);

    function invokeDeviceReadyListener(listener, event) {
      if (typeof listener === 'function') {
        listener.call(document, event);
      } else if (listener && typeof listener.handleEvent === 'function') {
        listener.handleEvent(event);
      }
    }

    document.addEventListener = function patchedAddEventListener(type, listener, options) {
      if (type === 'deviceready' && deviceReadyFired) {
        if (options && typeof options === 'object' && options.signal && options.signal.aborted) {
          return;
        }
        if (
          typeof listener === 'function'
          || (listener && typeof listener.handleEvent === 'function')
        ) {
          setTimeout(function () {
            if (options && typeof options === 'object' && options.signal && options.signal.aborted) {
              return;
            }
            invokeDeviceReadyListener(listener, new Event('deviceready'));
          }, 0);
        }
        return;
      }
      return originalAddEventListener(type, listener, options);
    };

    function fireDeviceReady() {
      if (deviceReadyFired) {
        return;
      }
      deviceReadyFired = true;
      document.dispatchEvent(new Event('deviceready'));
    }

    if (document.readyState === 'loading') {
      originalAddEventListener(
        'DOMContentLoaded',
        function () {
          setTimeout(fireDeviceReady, 0);
        },
        { once: true },
      );
    } else {
      setTimeout(fireDeviceReady, 0);
    }
  }
})();
