import {node, request} from './client.js';

const form = document.querySelector('#settings');
const restore = document.querySelector('#restore');
const status = document.querySelector('#policy-status');
const revision = document.querySelector('#revision');
let current;
let editRevision;
let promises = {};

form.addEventListener('input', () => { editRevision ??= current; });

export function notice(text) { status.textContent = text; }

export function bindPolicies(refresh) {
  const run = async (button, action) => {
    button.disabled = true;
    try {
      const installed = await action();
      editRevision = undefined;
      notice(`已生效 · 代次 ${installed.revision}`);
      await refresh();
    } catch (error) {
      notice(error.message);
      if (error.status === 409) {
        editRevision = undefined;
        await refresh();
      }
    } finally {
      button.disabled = false;
    }
  };
  form.onsubmit = event => {
    event.preventDefault();
    const {pair_ms, retention, hide_dot} = form.elements;
    run(event.submitter, () => request('/v1/policies', {expected:editRevision ?? current,
      policy:{pair_ms:pair_ms.valueAsNumber, retention:retention.valueAsNumber, hide_dot:hide_dot.checked,
        root_retention:promises}}));
  };
  restore.onsubmit = event => {
    event.preventDefault();
    run(event.submitter, () => request('/v1/restore', {expected:current, revision:Number(restore.elements.revision.value)}));
  };
}

export function renderPolicies(state) {
  const changed = current !== state.current.revision;
  current = state.current.revision;
  revision.textContent = `代次 ${current}`;
  if (editRevision === undefined) {
    for (const name of ['pair_ms', 'retention']) form.elements[name].value = state.current.policy[name];
    form.elements.hide_dot.checked = state.current.policy.hide_dot;
  }
  if (changed) {
    promises = {...state.current.policy.root_retention};
    const select = restore.elements.revision;
    select.replaceChildren(...state.history.filter(item => item.revision !== current).map(item => {
      const option = node('option', `代次 ${item.revision}`);
      option.value = item.revision;
      return option;
    }));
    for (const control of form.elements) control.disabled = false;
    for (const control of restore.elements) control.disabled = select.options.length === 0;
  }
}
