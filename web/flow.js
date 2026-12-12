import {node, request} from './client.js';

const changes = document.querySelector('#changes');
const range = document.querySelector('#range');
const gap = document.querySelector('#gap');
const resume = document.querySelector('#resume');
const labels = {move:'移动', moved_in:'移入', moved_out:'移出', write:'写完', remove:'移除',
  coverage_lost:'覆盖失联', coverage_opened:'覆盖接入', capture_gap:'采集断点'};
let after;
let instance;
let blocked = false;

function edge(endpoint) {
  return endpoint ? `${endpoint.root} · ${endpoint.name} [${endpoint.coverage}]` : '—';
}

function row({sequence, change}) {
  const boundary = !change.before && !change.after;
  const record = node('tr', undefined, boundary ? 'boundary' : '');
  record.append(...[sequence, labels[change.kind], edge(change.before),
    boundary && change.root ? `${change.root} [${change.coverage}]` : edge(change.after),
    change.revision].map(value => node('td', value)));
  return record;
}

resume.onclick = () => {
  after = undefined;
  instance = undefined;
  blocked = false;
  gap.hidden = true;
  resume.hidden = true;
  changes.replaceChildren();
};

export async function refreshFeed() {
  if (blocked) return;
  const query = new URLSearchParams({limit:'120'});
  if (after !== undefined) query.set('after', after);
  if (instance) query.set('instance', instance);
  try {
    const page = await request(`/v1/feed?${query}`);
    after = page.next;
    instance = page.instance;
    range.textContent = `保留 ${page.first}–${page.head} · 已读至 ${after}`;
    if (page.records.length) {
      document.querySelector('#empty')?.remove();
      changes.prepend(...page.records.slice().reverse().map(row));
      while (changes.rows.length > 180) changes.deleteRow(-1);
    }
  } catch (error) {
    if (error.status !== 410 && error.status !== 409) throw error;
    gap.textContent = `${error.message}。${error.data.root ? `${error.data.root} ` : ''}当前保留线 ${error.data.first}。`;
    gap.hidden = false;
    resume.hidden = false;
    blocked = true;
  }
}
