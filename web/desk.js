import {request} from './client.js';
import {renderCover} from './cover.js';
import {refreshFeed} from './flow.js';
import {bindPolicies, notice, renderPolicies} from './policies.js';
import {bindPreview, fillDraft} from './preview.js';

const connection = document.querySelector('#connection');
let active;
function refresh() {
  if (!active) active = update().finally(() => { active = undefined; });
  return active;
}

async function update() {
  const [state, policies] = await Promise.all([request('/v1/desk'), request('/v1/policies')]);
  connection.textContent = state.capture.failure ? '采集已停止' : '采集在线';
  connection.classList.toggle('bad', Boolean(state.capture.failure));
  renderCover(state, refresh, notice);
  renderPolicies(policies);
  fillDraft(policies.current.policy);
  await refreshFeed();
}

async function tick() {
  try {
    await refresh();
  } catch {
    connection.textContent = '暂未连接服务';
    connection.classList.add('bad');
  } finally {
    setTimeout(tick, 500);
  }
}

bindPolicies(refresh);
bindPreview(refresh);
tick();
