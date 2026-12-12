import {node, request} from './client.js';

const rootList = document.querySelector('#roots');
const processLine = document.querySelector('#process');
const counters = document.querySelector('#counters');
let previous;

export function renderCover(state, refresh, report) {
  processLine.textContent = `进程 ${state.process.pid} · ${state.process.kernel_watches} 个内核监听 · 覆盖 ${state.roots.filter(r => r.attached).length}/${state.roots.length}`;
  const identity = JSON.stringify(state.roots);
  if (identity !== previous) {
    previous = identity;
    rootList.replaceChildren(...state.roots.map(root => {
      const card = node('article', undefined, root.attached ? 'root' : 'root bad');
      const heading = node('div', undefined, 'root-title');
      heading.append(node('strong', root.name), node('small', root.attached ? '已连接' : '失联'));
      card.append(heading, node('p', root.path), node('p', `覆盖 ${root.coverage} / 节点 ${root.inode}`));
      if (!root.attached) {
        const button = node('button', '重新监听');
        button.onclick = async () => {
          button.disabled = true;
          try {
            await request('/v1/reattach', {root: root.name, coverage: root.coverage});
            await refresh();
          } catch (error) {
            button.disabled = false;
            report(error.message);
          }
        };
        card.append(button);
      }
      return card;
    }));
  }
  const settling = state.settlement;
  const retiring = settling.retirements.filter(item => !item.settled).map(item => item.revision);
  const closing = settling.retirements.length === 0 ? '无退场代次'
    : settling.settled ? '已结清' : `等待代次 ${retiring.join('、')}`;
  counters.replaceChildren(...[
    ['等候移动半边', state.capture.pending], ['旧代收尾', closing],
    ['看全旧版位置', settling.through ?? '—'],
    ['旧版仍可读', settling.retirements.length === 0 ? '—' : (settling.readable ? '是' : '已淘汰')],
    ['内核通知', state.capture.notices],
    ['采集断点', state.capture.overflows], ['开放描述符', state.process.open_fds],
    ['进程 CPU 毫秒', state.process.cpu_ms], ['峰值内存 KiB', state.process.peak_kib]
  ].flatMap(([label, value]) => [node('dt', label), node('dd', value)]));
}
