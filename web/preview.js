import {node, request} from './client.js';

const form = document.querySelector('#preview-form');
const windowInput = document.querySelector('#preview-window');
const startButton = document.querySelector('#preview-start');
const approveButton = document.querySelector('#preview-approve');
const status = document.querySelector('#preview-status');
const summary = document.querySelector('#preview-summary');
const details = document.querySelector('#preview-details');
const sections = document.querySelector('#preview-sections');
let session;
let timer;
let refreshPolicies = async () => {};

export function notice(text) { status.textContent = text; }

export function bindPreview(refresh) {
  refreshPolicies = refresh;
}

function label(value) {
  return value === null || value === undefined ? '—'
    : value.root ? `${value.root} · ${value.name} [${value.coverage}]` : String(value);
}

function edgeRow(record) {
  return `${record.kind}${record.reason ? ' · ' + record.reason : ''} ${label(record.before)} → ${label(record.after)}`;
}

function section(title, items, render) {
  const block = node('section', undefined, 'preview-block');
  block.append(node('h3', title), ...items.map(render));
  return block;
}

function settlement(side) {
  const values = side.unilateral.map(item => item.settled_ms).filter(value => value !== null);
  if (!values.length) return `${side.policy.pair_ms} 毫秒等待窗 · 无单边`;
  const ordered = values.slice().sort((a, b) => a - b);
  const median = ordered[Math.floor(ordered.length / 2)];
  return `${side.policy.pair_ms} 毫秒等待窗 · ${values.length} 笔单边 · 中位 ${median.toFixed(1)} 毫秒`;
}

function render(state) {
  const compared = state.compared_revision;
  summary.replaceChildren(
    node('p', `比较 代次 ${compared} 的现行策略 与 草案（投影为代次 ${state.projected_revision}）`),
    node('p', `状态 ${state.state}${state.close_reason ? ' · ' + state.close_reason : ''} · 通知 ${state.observed_notices}`),
    node('p', `现行交付 ${state.records.current.length} 条 · 草案交付 ${state.records.draft.length} 条 · 仅现行 ${state.only_current_records} 条 · 仅草案 ${state.only_draft_records} 条`),
    node('p', `单边结清 · 现行 ${settlement(state.settle.current)}；草案 ${settlement(state.settle.draft)}`));
  if (state.stale) {
    summary.append(node('p', `比较已失效：预演比较代次 ${compared}，当前已为代次 ${state.current_revision}，须重新预演后再批准。`, 'stale'));
  }
  sections.replaceChildren(
    section('两边都交付（逐项）', state.items.filter(item => item.current.length && item.draft.length), item => {
      const row = node('p', `${item.track} · ${item.same_delivery ? '一致' : '有差异'}`);
      if (!item.same_delivery) {
        row.append(node('small', `现行 ${item.current.map(edgeRow).join(' / ')}；草案 ${item.draft.map(edgeRow).join(' / ')}`));
      }
      return row;
    }),
    section('仅现行策略可见', state.only_current, item => node('p', item.current.map(edgeRow).join(' / '))),
    section('仅草案策略可见', state.only_draft, item => node('p', item.draft.map(edgeRow).join(' / '))),
    section('草案抑制（不进入交付）', state.suppressed.draft, item => node('p', `${item.kind} ${label(item.before)} → ${label(item.after)}`)));
  approveButton.disabled = state.stale || !state.done || !state.approval;
  approveButton.dataset.approval = state.approval ?? '';
  details.hidden = false;
}

async function poll(id) {
  clearTimeout(timer);
  try {
    const state = await request(`/v1/preview/${id}`);
    session = state;
    render(state);
    if (!state.done) timer = setTimeout(() => poll(id), 250);
  } catch (error) {
    notice(error.message);
  }
}

startButton.onclick = async () => {
  startButton.disabled = true;
  approveButton.disabled = true;
  details.hidden = true;
  try {
    const active = (await request('/v1/policies')).current;
    const draft = {
      pair_ms: Number(form.elements.pair_ms.value),
      retention: Number(form.elements.retention.value),
      hide_dot: form.elements.hide_dot.checked,
    };
    const created = await request('/v1/preview', {
      expected: active.revision, policy: draft, window_ms: Number(windowInput.value)});
    notice(`预演比较代次 ${created.compared_revision}，草案投影为代次 ${created.projected_revision}`);
    session = created;
    details.hidden = false;
    approveButton.disabled = true;
    poll(created.id);
  } catch (error) {
    notice(error.message);
  } finally {
    startButton.disabled = false;
  }
};

approveButton.onclick = async () => {
  if (!session) return;
  approveButton.disabled = true;
  try {
    const installed = await request('/v1/policies', {
      expected: session.compared_revision,
      policy: session.candidate_policy,
      approval: approveButton.dataset.approval});
    notice(`已按预演草案发布 · 代次 ${installed.revision}`);
    await refreshPolicies();
  } catch (error) {
    notice(error.message);
  } finally {
    approveButton.disabled = false;
  }
};

export function fillDraft(policy) {
  if (!form || !policy) return;
  if (document.activeElement && form.contains(document.activeElement)) return;
  form.elements.pair_ms.value = policy.pair_ms;
  form.elements.retention.value = policy.retention;
  form.elements.hide_dot.checked = policy.hide_dot;
}
