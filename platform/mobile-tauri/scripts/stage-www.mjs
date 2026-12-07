#!/usr/bin/env node
/**
 * Stage BioModStack mobile web assets into platform/mobile-tauri/www/ by reusing
 * the exported pure builders from platform/mobile-cordova/scripts/prepare-bms-assets.mjs
 * without writing anything into platform/mobile-cordova/.
 */
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  buildBundleDescriptor,
  buildMobileShellCss,
  buildMobileShellScript,
  buildPreflightCss,
  buildPreflightScript,
  buildRuntimeConfigScript,
  buildShimScript,
  buildUpdateLoaderScript,
  exists,
  normalizeConfig,
  patchIndexHtml,
  readJson,
  readManagedRuntimeReceipt,
  resolveFrontendDir,
  run,
} from '../../mobile-cordova/scripts/prepare-bms-assets.mjs';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const tauriProjectRoot = path.resolve(__dirname, '..');

function parseArgs(argv) {
  const out = {
    config: path.join(tauriProjectRoot, 'mobile.runtime.emulator.json'),
    outDir: path.join(tauriProjectRoot, 'www'),
  };
  for (let i = 0; i < argv.length; i += 1) {
    const token = argv[i];
    if (token === '--config') {
      if (!argv[i + 1]) throw new Error('--config requires a path');
      out.config = path.resolve(argv[i + 1]);
      i += 1;
    } else if (token === '--out-dir') {
      if (!argv[i + 1]) throw new Error('--out-dir requires a path');
      out.outDir = path.resolve(argv[i + 1]);
      i += 1;
    } else {
      throw new Error(`Unknown argument: ${token}`);
    }
  }
  return out;
}

async function main(argv = process.argv.slice(2)) {
  const args = parseArgs(argv);
  const runtimeConfig = normalizeConfig(await readJson(args.config));
  if (!runtimeConfig.managedRuntime) {
    runtimeConfig.managedRuntime = await readManagedRuntimeReceipt();
  }

  const resolvedCheckout = path.isAbsolute(runtimeConfig.frontendCheckout)
    ? runtimeConfig.frontendCheckout
    : path.resolve(tauriProjectRoot, runtimeConfig.frontendCheckout);
  const frontendDir = await resolveFrontendDir(resolvedCheckout);
  const viteOutDir = path.join(tauriProjectRoot, '.cache', 'bms-frontend-dist');
  const wwwDir = args.outDir;
  const indexPath = path.join(wwwDir, 'index.html');
  const bridgePath = path.join(tauriProjectRoot, 'src-tauri', 'src', 'bridge.js');

  if (!(await exists(bridgePath))) {
    throw new Error(`Missing Tauri WebView bridge script at ${bridgePath}`);
  }

  await fs.rm(wwwDir, { recursive: true, force: true });
  await fs.mkdir(wwwDir, { recursive: true });

  let bundledDescriptor;
  if (runtimeConfig.remoteUiUrl) {
    console.log('Preparing trusted remote-live Tauri shell (remoteUiUrl configured)');
    await fs.writeFile(
      indexPath,
      '<!doctype html>\n<html><head><meta charset="UTF-8"><title>BioModStack</title></head><body><div id="root"></div></body></html>\n',
      'utf8',
    );
    bundledDescriptor = buildBundleDescriptor(await fs.readFile(indexPath, 'utf8'), {
      version: runtimeConfig.bundledUiVersion,
      shellApiVersion: runtimeConfig.shellApiVersion,
    });
  } else {
    const packageJsonPath = path.join(frontendDir, 'package.json');
    const nodeModulesPath = path.join(frontendDir, 'node_modules');
    if (!(await exists(packageJsonPath))) {
      throw new Error(`Missing ${packageJsonPath}`);
    }
    if (!(await exists(nodeModulesPath))) {
      throw new Error(
        `Expected ${nodeModulesPath}. Bootstrap the source checkout once with pnpm install --frozen-lockfile before running this wrapper.`,
      );
    }

    console.log(`Using BioModStack frontend at: ${frontendDir}`);
    for (const viewer of [
      { pkg: '@bms/jbrowse-viewer', rel: 'alignment-viewers/jbrowse/dist/viewer.js' },
      { pkg: '@bms/av2-viewer', rel: 'alignment-viewers/av2/dist/viewer.js' },
      { pkg: '@bms/biojs-viewer', rel: 'alignment-viewers/biojs/dist/vendor' },
    ]) {
      if (!(await exists(path.join(frontendDir, viewer.rel)))) {
        console.log(`Building workspace viewer dependency: ${viewer.pkg}`);
        run('pnpm', ['--filter', viewer.pkg, 'build'], {
          cwd: frontendDir,
          env: process.env,
        });
      }
    }
    console.log(`Building Vite assets into: ${viteOutDir}`);
    run('pnpm', ['exec', 'vite', 'build', '--base', './', '--outDir', viteOutDir, '--emptyOutDir'], {
      cwd: frontendDir,
      env: process.env,
    });
    await fs.cp(viteOutDir, wwwDir, { recursive: true });
    bundledDescriptor = buildBundleDescriptor(await fs.readFile(indexPath, 'utf8'), {
      version: runtimeConfig.bundledUiVersion,
      shellApiVersion: runtimeConfig.shellApiVersion,
    });
  }

  await fs.copyFile(bridgePath, path.join(wwwDir, 'cordova.js'));
  await fs.writeFile(path.join(wwwDir, 'bms-runtime-config.js'), buildRuntimeConfigScript(runtimeConfig), 'utf8');
  await fs.writeFile(path.join(wwwDir, 'bms-cordova-shim.js'), buildShimScript(), 'utf8');
  await fs.writeFile(path.join(wwwDir, 'bms-cordova-mobile-shell.js'), buildMobileShellScript(), 'utf8');
  await fs.writeFile(path.join(wwwDir, 'bms-cordova-mobile-shell.css'), buildMobileShellCss(), 'utf8');
  await fs.writeFile(path.join(wwwDir, 'bms-cordova-update-loader.js'), buildUpdateLoaderScript(bundledDescriptor), 'utf8');
  await fs.writeFile(path.join(wwwDir, 'bms-cordova-preflight.js'), buildPreflightScript(), 'utf8');
  await fs.writeFile(path.join(wwwDir, 'bms-cordova-preflight.css'), buildPreflightCss(), 'utf8');
  await patchIndexHtml(indexPath, runtimeConfig);

  console.log(`Prepared Tauri mobile web assets in: ${wwwDir}`);
}

main().catch((error) => {
  console.error(error.stack || String(error));
  process.exit(1);
});
