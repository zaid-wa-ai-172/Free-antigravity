'use strict';

const $ = (id) => document.getElementById(id);
const provider = $('provider');
const model = $('model');
const upstream = $('upstream');
const keyEnv = $('key-env');
const output = $('command');
const copy = $('copy');
const copyStatus = $('copy-status');
let catalog;

function selectProvider() {
  const p = catalog.providers.find(({id}) => id === provider.value);
  $('provider-notes').textContent = p.notes;
  const docs = $('provider-link');
  docs.hidden = !p.docs;
  if (p.docs) docs.setAttribute('href', p.docs);
  else docs.removeAttribute('href');
  $('model-list').replaceChildren(...p.models.map((name) => new Option(name, name)));
  $('custom').hidden = p.id !== 'custom';
  upstream.placeholder = p.base_url;
  model.value = p.models[0] || '';
  updateCommand();
}

function updateCommand() {
  const p = catalog.providers.find(({id}) => id === provider.value);
  const modelId = model.value.trim();
  const key = p.id === 'custom' ? keyEnv.value.trim() : p.key_env;
  const keyOk = !key || /^[A-Za-z_][A-Za-z0-9_]*$/.test(key);
  const guide = $('key-guide');
  guide.textContent = key && keyOk
    ? `Set ${key} in your terminal before running this command. Never paste your key into this page.`
    : p.local ? 'No API key is needed. Start your local model server first.'
    : 'If your endpoint needs a key, enter only the environment variable name.';
  copyStatus.textContent = '';
  copy.disabled = true;
  if (!/^[a-z0-9][a-z0-9._/:@+\-]*$/i.test(modelId)) {
    output.textContent = modelId ? 'Use a model ID without spaces or shell characters.' : 'Enter a model ID to build the launch command.';
    return;
  }
  const parts = [catalog.command, 'run', '--provider', p.id, '--model', modelId];
  if (p.id === 'custom') {
    const url = upstream.value.trim();
    // Restrict generated commands to shell-safe endpoint URLs without credentials,
    // query strings, or fragments. Other forms can be entered in a terminal.
    let safeUrl = false;
    if (/^https?:\/\/[a-z0-9.-]+(?::[0-9]{1,5})?(?:\/[a-z0-9._~/:+\-]*)?$/i.test(url)) {
      try { safeUrl = Boolean(new URL(url).hostname); } catch { /* invalid URL */ }
    }
    if (!safeUrl) {
      output.textContent = 'Enter an HTTP(S) base URL without credentials, spaces, query strings or fragments.';
      return;
    }
    if (!keyOk) {
      output.textContent = 'Use an environment variable name such as MY_API_KEY, not the key itself.';
      return;
    }
    parts.push('--upstream', url);
    if (key) parts.push('--key-env', key);
  }
  output.textContent = parts.join(' ');
  copy.disabled = false;
}

copy.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(output.textContent);
    copyStatus.textContent = 'Command copied.';
  } catch {
    copyStatus.textContent = 'Select and copy the command manually.';
  }
});
provider.addEventListener('change', selectProvider);
for (const field of [model, upstream, keyEnv]) field.addEventListener('input', updateCommand);

async function loadCatalog() {
  try {
    const response = await fetch('/catalog.json', {cache: 'no-store'});
    if (!response.ok) throw new Error('Catalog unavailable');
    catalog = await response.json();
    provider.replaceChildren(...catalog.providers.map(({id, label}) => new Option(label, id)));
    provider.value = 'ollama';
    selectProvider();
    $('catalog-status').hidden = true;
    $('config').hidden = false;
  } catch {
    $('catalog-status').textContent = 'Could not load the provider catalog. Restart the dashboard and refresh.';
  }
}
loadCatalog();
