"""折径故障换班演练。

以 192 次“写入 intake 后移入 press”的持续写移为基准，在同一服务进程内复演：

1. stale   接收方位置过期（保留线越过旧游标，410 不是“没有新变化”）
2. lost    某个目录实际失联（coverage_lost，其余旁路继续交付）
3. hidden  线上策略让纯隐藏名事件静默（hide_dot，事件流并未中断）
4. combo   静默与位置过期同时出现
5. misop   误操作：目录身份未确认时，HTTP 成功响应不能当作覆盖恢复凭据

每个现场输出可交叉核对的证据（HTTP 状态与响应体、/v1/desk 覆盖视图、
文件系统 stat 身份、/proc fdinfo 内核监听数、接收方逐页领取计数），
并显式断言同一进程持续服务、旁路移动在故障期间继续交付。

复跑：python3 -m examples.handover_drill            # 全部现场
     python3 -m examples.handover_drill stale lost  # 指定现场
"""
import argparse
import http.client
import json
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .produce import whirl
from .session import Session

BASELINE = 192


def call(session, path, payload=None):
    """原样返回 HTTP 状态与解析后的响应体，便于把失败响应也留作证据。

    命令类 POST 被拒绝时服务端按合同关闭连接，这里对断连做一次重试，
    重试仍失败则返回 None 状态，由调用方按证据缺口登记，不吞掉事实。
    """
    for attempt in range(2):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(session.url + path, data=data,
                          headers={'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=8) as response:
                return response.code, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())
        except (http.client.RemoteDisconnected, ConnectionError, TimeoutError):
            if attempt == 1:
                return None, {'error': '连接被对端关闭或超时，需重试复核'}
            time.sleep(.05)


def fs_identity(path):
    """文件系统侧的独立身份证据，不经过折径 HTTP。"""
    try:
        stat = os.stat(path)
    except FileNotFoundError:
        return {'exists': False, 'device': None, 'inode': None}
    return {'exists': True, 'device': stat.st_dev, 'inode': stat.st_ino}


def kernel_watches(process):
    """旁路读取 /proc，独立核对内核监听数与工作面自报值是否一致。"""
    with open(f"/proc/{process['pid']}/fdinfo/{process['watch_fd']}") as stream:
        return sum(line.startswith('inotify wd:') for line in stream)


class Receiver(Thread):
    """真实接收方：长轮询增量领取，遇到 410 按保留线重同步并记下缺口。"""

    def __init__(self, session):
        super().__init__(name='handover-receiver', daemon=True)
        self.session = session
        self.stop_event = Event()
        self.cursor = None
        self.instance = None
        self.kinds = Counter()
        self.pages = 0
        self.resyncs = []
        self.foreign_rejections = 0
        self.last_sequence = 0
        self.names = set()

    def run(self):
        while not self.stop_event.is_set():
            path = '/v1/feed?limit=512&wait=1'
            if self.cursor is not None:
                path += f'&after={self.cursor}&instance={self.instance}'
            status, body = call(self.session, path)
            if status == 410:
                # 标准处置：旧位置已掉出保留区间，带缺口标记从保留线前一位续读。
                self.resyncs.append({'stale_cursor': self.cursor,
                                     'retention_first': body['first'], 'head': body['head']})
                self.cursor = body['first'] - 1
                continue
            if status == 409:
                self.foreign_rejections += 1
                continue
            self.pages += 1
            self.instance = body['instance']
            for item in body['records']:
                # 重同步后保留线之前的记录可能已统计过，按单调序号去重，
                # 与真实接收方“同实例同序号只入账一次”的行为一致。
                if item['sequence'] <= self.last_sequence:
                    continue
                self.last_sequence = item['sequence']
                change = item['change']
                for edge in (change.get('before'), change.get('after')):
                    if edge:
                        self.names.add(edge['name'])
                self.kinds[change['kind']] += 1
            self.cursor = body['next']

    def stop(self):
        self.stop_event.set()
        self.join(timeout=3)

    def evidence(self):
        return {'cursor': self.cursor, 'instance': self.instance, 'pages': self.pages,
                'kinds': dict(self.kinds), 'resyncs': self.resyncs,
                'foreign_rejections': self.foreign_rejections,
                'last_sequence': self.last_sequence}


def lagging_consumer_resync(session, stale_cursor, instance):
    """一次性掉队消费者探针：用旧游标领取，验证 410 后按保留线重同步成功。

    与全程运行的主接收方相互独立，既确定性验证过期处置，又不破坏
    “旁路 192 次移动一次不少”的连续交付证据。
    """
    rejected_status, rejected = call(
        session, f'/v1/feed?after={stale_cursor}&instance={instance}')
    if rejected_status != 410:
        return {'possible': False, 'http': rejected_status, 'body': rejected}
    # 高负载下保留线在请求间继续前移，重同步请求本身可能再收 410；
    # 真实接收方按每次响应的最新保留线重新锚定，直到拿到 200。
    resume_cursor = rejected['first'] - 1
    reanchors = []
    for _ in range(8):
        resumed_status, resumed = call(
            session, f'/v1/feed?after={resume_cursor}&instance={instance}&limit=64')
        if resumed_status == 200:
            break
        if resumed_status == 410:
            reanchors.append({'from_cursor': resume_cursor, 'new_first': resumed['first']})
            resume_cursor = resumed['first'] - 1
            continue
        resumed = {'error': resumed.get('error'), 'status': resumed_status}
        break
    return {
        'possible': True,
        'stale': {'http': rejected_status, 'cursor': stale_cursor,
                  'retention_first': rejected['first'], 'head': rejected['head'],
                  'error': rejected['error']},
        'resume': {'http': resumed_status, 'from_cursor': resume_cursor,
                   'records': len(resumed.get('records', [])),
                   'first_sequence': resumed['records'][0]['sequence']
                   if resumed.get('records') else None,
                   'next': resumed.get('next'), 'head': resumed.get('head')},
        'reanchors': reanchors,
        'gap_sequences': [stale_cursor + 1, rejected['first'] - 1],
    }


def start_load(session, pool, prefix, hidden, count=BASELINE, pace=.004):
    """启动持续写移负载，并等到事件头确实前进，证明流量已在交付。"""
    future = pool.submit(whirl, session.base, count, pace, prefix, 0, hidden)
    session.wait(lambda: session.desk()['head'] > 0, timeout=10)
    return future


def wait_name(session, receiver, name, timeout=15):
    """由持续运行的接收方按端点名见证记录，不依赖保留区间翻页（短保留窗也可靠）。"""
    return session.wait(lambda: name in receiver.names, timeout=timeout)


def wait_record(session, name, kind='write', coverage=None, timeout=15):
    """等待一条按端点名定位的记录入库（可选要求特定覆盖号）。

    适用于保留窗足够大的现场；短保留窗请改用 wait_name，由实时接收方见证。
    """
    def match():
        for item in changes_tail(session, kind):
            edge = item['change'].get('after') or item['change'].get('before')
            if edge and edge['name'] == name and (coverage is None or edge['coverage'] == coverage):
                return item
        return None
    return session.wait(match, timeout=timeout)


def root_card(desk, name):
    return next(root for root in desk['roots'] if root['name'] == name)


def changes_tail(session, kind=None):
    """翻遍当前保留区间返回全部记录（可选按类型过滤）。

    保留区间最大 8192 条、每页上限 512，因此最多 16 次请求；
    不依赖只看第一页的 session.changes，避免探针记录落在窗口后部时漏检。
    高负载短保留窗下翻页可能撞上滑动的保留线（410），此时重新锚定到最新
    保留线继续，避免把“窗口在移动”误判成故障。
    """
    found = []
    cursor = session.desk()['first'] - 1
    head = session.desk()['head']
    while cursor < head:
        status, body = call(session, f'/v1/feed?after={cursor}&limit=512')
        if status == 410:                       # 保留线在翻页期间前移，重新锚定
            cursor = body['first'] - 1
            head = body['head']
            continue
        assert status == 200, (status, body)
        found.extend(item for item in body['records']
                     if kind is None or item['change']['kind'] == kind)
        if body['next'] == cursor:
            break
        cursor = body['next']
        head = body['head']
    return found


def triage(session, legacy_cursor=None):
    """60 秒分诊：一次 desk、一次 policies、一次头部探测，可选旧游标探测。

    三个轴各自独立：位置轴看 HTTP 码，覆盖轴看 attached 与 device/inode，
    策略轴看 hide_dot。任一轴异常都不能用“没有新变化”一笔带过。
    """
    began = time.monotonic()
    desk = session.desk()
    head_status, head_body = call(session, f"/v1/feed?after={desk['head']}&wait=0")
    axes = {
        'elapsed_ms': round((time.monotonic() - began) * 1000, 1),
        'instance': desk['instance'],
        'bounds': {'first': desk['first'], 'head': desk['head']},
        'revision': desk['revision']['revision'],
        'hide_dot': desk['revision']['policy']['hide_dot'],
        'retention': desk['revision']['policy']['retention'],
        'capture_failure': desk['capture']['failure'],
        'head_probe': {'http': head_status, 'records': len(head_body.get('records', [])),
                       'next': head_body.get('next')},
        'roots': [{'name': r['name'], 'attached': r['attached'], 'coverage': r['coverage'],
                   'device': r['device'], 'inode': r['inode']} for r in desk['roots']],
    }
    if legacy_cursor is not None:
        status, body = call(session,
                            f'/v1/feed?after={legacy_cursor}&instance={desk["instance"]}')
        axes['legacy_cursor_probe'] = {'cursor': legacy_cursor, 'http': status,
                                       'first': body.get('first'), 'head': body.get('head'),
                                       'error': body.get('error')}
    axes['lost_roots'] = [r['name'] for r in axes['roots'] if not r['attached']]
    return axes


def same_process(before, after):
    return before['process']['pid'] == after['process']['pid'] and \
        before['process']['start_ticks'] == after['process']['start_ticks']


def check(name, condition, detail=None):
    """单条交叉核对结论；condition 为 False 时由主程序汇总为失败并退出非零。"""
    return {'name': name, 'pass': bool(condition), 'detail': detail}


def record_names(session, kind):
    return [(item['change'].get('after') or item['change'].get('before'))['name']
            for item in changes_tail(session, kind)]


def press_ground_truth(session, prefixes):
    """文件系统侧地面真值：press 中实际落地的基准产物数。

    只统计形如 <前缀>-<四位序号>.bin 的写移产物，排除同前缀的人工探针文件
    （如“组合挤兑-00”“组合显式探针”），避免把处置动作误计成负载产物。
    """
    files = [p for p in (session.base / 'press').iterdir()
             if any(p.name.startswith(pre) for pre in prefixes)
             and p.suffix == '.bin' and p.stem.rsplit('-', 1)[-1].isdigit()]
    return len(files)


# ---------- 现场一：接收方位置过期 ----------

def stale(session):
    initial = session.desk()
    receiver = Receiver(session)
    receiver.start()
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = start_load(session, pool, '位置', hidden=True)
        session.wait(lambda: session.desk()['head'] >= 24)
        legacy = session.desk()['head']          # 接收方掉队后持有的旧游标
        session.publish(retention=128)           # 保留线前移；128 足以让旧游标确定过期
        for index in range(24):                  # 同步制造足够增量触发缩容
            session.write('press', f'挤兑-{index:02d}')
        # 明确等待保留线越过旧游标，把“过期”做成确定性事件，而不是碰运气。
        session.wait(lambda: session.desk()['first'] > legacy + 1, timeout=10)
        status410, body410 = call(session, f'/v1/feed?after={legacy}&instance={initial["instance"]}')
        assert status410 == 410, (status410, body410)
        fresh_head = session.desk()['head']
        status_empty, body_empty = call(session, f'/v1/feed?after={fresh_head}&wait=0')
        status_ahead, body_ahead = call(session, f'/v1/feed?after={fresh_head + 50}')
        # 独立的掉队消费者探针：验证 410 后按保留线重同步，不影响主接收方的连续计数。
        lag_probe = lagging_consumer_resync(session, legacy, initial['instance'])
        session.publish(retention=1024)          # 恢复保留窗，已淘汰记录不会回来
        future.result()
    receiver.stop()
    final = session.desk()
    return {
        'scene': 'stale', 'baseline_writes_moves': BASELINE,
        'triage_before': triage(session, legacy_cursor=legacy),
        'evidence': {
            'legacy_cursor': legacy,
            'stale_probe': {'http': status410, 'error': body410['error'],
                            'retention_first': body410['first'], 'head': body410['head'],
                            'cursor_before_first_minus_one': legacy < body410['first'] - 1},
            'empty_page_is_not_stale': {'http': status_empty,
                                        'records': len(body_empty['records']),
                                        'next': body_empty['next']},
            'ahead_probe': {'http': status_ahead, 'error': body_ahead['error']},
            'lagging_consumer': lag_probe,
            'receiver': receiver.evidence(),
            'press_files': press_ground_truth(session, ['位置']),
            'same_process': same_process(initial, final),
            'process': final['process'],
        },
        'action': '接收方按 410 响应体的 first-1 重同步，重扫目录名字集合补齐缺口后续读',
        'continue_after': '游标不早于保留线的接收方可立即续读；掉队接收方重同步后可续读',
        'remaining_gap': f"序号 {lag_probe['gap_sequences'][0]} 至 {lag_probe['gap_sequences'][1]} 已淘汰，HTTP 无法补取，须靠名字集合重核对销账",
        'checks': [
            check('旧游标读取返回 410 而非空 200', status410 == 410
                  and body410['first'] > legacy + 1, body410.get('error')),
            check('头部位置读取为 200（持续流量下可能带新记录），与 410 严格区分',
                  status_empty == 200 and body_empty['next'] == body_empty['head']
                  and body_empty['next'] >= fresh_head,
                  {'http': status_empty, 'next': body_empty['next'],
                   'head': body_empty['head'], 'probed_at': fresh_head}),
            check('超前位置被 409 拒绝', status_ahead == 409, body_ahead.get('error')),
            check('掉队消费者收到 410，并从保留线 first-1 重同步成功续读',
                  lag_probe['possible'] and lag_probe['resume']['http'] == 200
                  and lag_probe['resume']['from_cursor'] >= lag_probe['stale']['retention_first'] - 1,
                  lag_probe),
            check('主接收方全程未掉队，192 次旁路移动一次不少且文件全部落地',
                  receiver.kinds.get('move') == BASELINE and not receiver.resyncs
                  and press_ground_truth(session, ['位置']) == BASELINE,
                  receiver.evidence()),
            check('主接收方最终游标追到服务头部且实例一致',
                  receiver.cursor == final['head'] and receiver.instance == final['instance']),
            check('全程同一进程', same_process(initial, final)),
        ],
    }


# ---------- 现场二：目录实际失联 ----------

def lost(session):
    initial = session.desk()
    reserve = session.base / 'reserve'
    retired = session.base / 'retired'
    before_identity = root_card(initial, 'reserve')
    receiver = Receiver(session)
    receiver.start()
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = start_load(session, pool, '失联', hidden=True)
        reserve.rename(retired)                  # 触发内核 MOVE_SELF，监听被摘
        session.wait(lambda: not root_card(session.desk(), 'reserve')['attached'])
        dark_desk = session.desk()
        absent_status, absent_body = call(session, '/v1/reattach',
                                          {'root': 'reserve', 'coverage': 1})
        lost_record = session.wait(lambda: changes_tail(session, 'coverage_lost') or None)
        triage_dark = triage(session)             # 仍在失联窗口内采集
        retired.rename(reserve)                  # 原物理目录归位（dev/inode 不变）
        opened_status, opened = call(session, '/v1/reattach',
                                     {'root': 'reserve', 'coverage': 1})
        session.write('reserve', '复接后探针')
        wait_record(session, '复接后探针', coverage=2)
        future.result()
    receiver.stop()
    final = session.desk()
    after_identity = root_card(final, 'reserve')
    return {
        'scene': 'lost', 'baseline_writes_moves': BASELINE,
        'triage_during_dark': triage_dark,
        'evidence': {
            'identity_before': {'device': before_identity['device'], 'inode': before_identity['inode']},
            'desk_during_dark': {'attached': root_card(dark_desk, 'reserve')['attached'],
                                 'coverage_kept': root_card(dark_desk, 'reserve')['coverage']},
            'fs_during_dark': {'reserve_path': fs_identity(reserve),
                               'retired_path': fs_identity(retired)},
            'reattach_while_absent': {'http': absent_status, 'errno': absent_body.get('errno'),
                                      'error': absent_body['error']},
            'coverage_lost_record': lost_record[-1]['change'],
            'reattach_same_identity': {'http': opened_status, 'root': opened},
            'identity_after': {'device': after_identity['device'], 'inode': after_identity['inode']},
            'inode_unchanged': before_identity['inode'] == after_identity['inode'],
            'kernel_watches_desk': final['process']['kernel_watches'],
            'kernel_watches_proc': kernel_watches(final['process']),
            'receiver': receiver.evidence(),
            'press_files': press_ground_truth(session, ['失联']),
            'same_process': same_process(initial, final),
            'process': final['process'],
        },
        'action': '路径归位并核对 dev/inode 与失联前一致后，带失联时保留的覆盖号 POST /v1/reattach',
        'continue_after': '复接成功后新覆盖号下的事件立即续交；intake/press 旁路全程未中断',
        'remaining_gap': 'reserve 失联窗口内的变更内核从未上报，复接不追溯，须重扫该目录名字集合补缺口',
        'checks': [
            check('失联期间 desk 显示 detached 且保留旧覆盖号',
                  not root_card(dark_desk, 'reserve')['attached']
                  and root_card(dark_desk, 'reserve')['coverage'] == 1),
            check('失联事件 coverage_lost 落账且原因可追溯',
                  lost_record[-1]['change']['kind'] == 'coverage_lost'
                  and lost_record[-1]['change']['coverage'] == 1
                  and lost_record[-1]['change']['reason'] == 'directory_detached'),
            check('路径不存在时重接被 409 拒绝并带 errno',
                  absent_status == 409 and absent_body.get('errno') == 2),
            check('复接返回 200 且 dev/inode 与失联前一致、覆盖号递增到 2',
                  opened_status == 200 and after_identity['inode'] == before_identity['inode']
                  and after_identity['coverage'] == 2, opened),
            check('复接后探针以新覆盖号交付', wait_record(session, '复接后探针', coverage=2) is not None),
            check('/proc 旁路监听数与工作面自报一致',
                  kernel_watches(final['process']) == final['process']['kernel_watches'] == 3),
            check('旁路 192 次移动在失联期间持续交付',
                  receiver.kinds.get('move') == BASELINE
                  and press_ground_truth(session, ['失联']) == BASELINE),
            check('全程同一进程', same_process(initial, final)),
        ],
    }


# ---------- 现场三：线上策略让纯隐藏名静默 ----------

def hidden(session):
    initial = session.desk()
    receiver = Receiver(session)
    receiver.start()
    with ThreadPoolExecutor(max_workers=3) as pool:
        visible_batch = pool.submit(whirl, session.base, BASELINE, .004, '显式', 0, False)
        session.wait(lambda: session.desk()['head'] >= 20)
        revision2 = session.publish(hide_dot=True)   # 在线切换：纯点端事件开始静默
        hidden_batch = start_load(session, pool, '隐式', hidden=True)
        time.sleep(.15)
        session.write('press', '.驻留点')             # 隐藏名写入：应被抑制
        time.sleep(.1)
        dot_path = session.base / 'press' / '.驻留点'
        dot_exists = dot_path.exists()
        session.write('press', '显式探针')            # 显式名写入：必须照常交付
        wait_record(session, '显式探针')
        visible_batch.result()
        hidden_batch.result()
        revision3 = session.publish(hide_dot=False)  # 策略复原
        session.write('press', '.复显点')
        wait_record(session, '.复显点')
    receiver.stop()
    final = session.desk()
    write_names = set(record_names(session, 'write'))
    move_names = set(record_names(session, 'move'))
    return {
        'scene': 'hidden', 'baseline_writes_moves': BASELINE,
        'triage_silent': triage(session),
        'evidence': {
            'policy_revisions': {'silent_revision': revision2['revision'],
                                 'restored_revision': revision3['revision'],
                                 'policies_snapshot': session.get('/v1/policies')},
            'dot_write_suppressed_but_present_on_disk': dot_exists,
            'explicit_probe_delivered_under_silence': True,
            'suppressed_dot_names': sorted(n for n in ('.驻留点',) if n not in write_names),
            'restored_dot_name_delivered': '.复显点' in write_names,
            'explicit_probe_name_delivered': '显式探针' in write_names,
            'receiver': receiver.evidence(),
            'write_count_minus_probes': receiver.kinds.get('write', 0),
            'move_count': receiver.kinds.get('move', 0),
            'move_names_sample': sorted(move_names)[:3],
            'press_files': press_ground_truth(session, ['显式', '隐式']),
            'same_process': same_process(initial, final),
            'process': final['process'],
        },
        'action': 'GET /v1/policies 确认 hide_dot 代次；需要隐藏名时发布 hide_dot=false 新代次，不需要则维持并登记',
        'continue_after': '只消费普通显式名的接收方全程无缝续读；移动事件因落点为显式名从未被抑制',
        'remaining_gap': '静默代次内被抑制的纯隐藏名变更不补发，需要这批变化的接收方须按文件系统重扫销账',
        'checks': [
            check('静默代次的纯隐藏名写入被抑制但文件在磁盘上',
                  dot_exists and '.驻留点' not in write_names),
            check('同代次显式名写入照常交付', '显式探针' in write_names),
            check('策略复原后新的隐藏名写入恢复交付', '.复显点' in write_names),
            check('两批共 384 次移动全部交付（移动落点为显式名，不被抑制）',
                  receiver.kinds.get('move') == 2 * BASELINE),
            check('显式批次 192 次写入全部落账',
                  sum(1 for n in write_names if n.startswith('显式-')) == BASELINE),
            check('隐式批次 192 次隐藏写入全部静默',
                  not any(n.startswith('.隐式-') for n in write_names)),
            check('策略快照记录了静默代次与复原代次',
                  revision2['policy']['hide_dot'] is True
                  and revision3['policy']['hide_dot'] is False),
            check('全程同一进程', same_process(initial, final)),
        ],
    }


# ---------- 现场四：静默与位置过期同时出现 ----------

def combo(session):
    initial = session.desk()
    receiver = Receiver(session)
    receiver.start()
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = start_load(session, pool, '组合', hidden=True)
        session.wait(lambda: session.desk()['head'] >= 24)
        legacy = session.desk()['head']
        session.publish(hide_dot=True, retention=128)  # 同代次同时打开静默与短保留
        for index in range(24):
            session.write('press', f'组合挤兑-{index:02d}')
        session.wait(lambda: session.desk()['first'] > legacy + 1, timeout=10)
        status410, body410 = call(session, f'/v1/feed?after={legacy}&instance={initial["instance"]}')
        assert status410 == 410, (status410, body410)
        # 独立掉队消费者探针：在静默窗口内同时验证 410 重同步，不打断主接收方。
        lag_probe = lagging_consumer_resync(session, legacy, initial['instance'])
        time.sleep(.1)
        session.write('press', '.组合驻留')
        time.sleep(.1)
        dot_present = (session.base / 'press' / '.组合驻留').exists()
        session.write('press', '组合显式探针')
        wait_name(session, receiver, '组合显式探针')   # 短保留窗由实时接收方见证
        triage_combo = triage(session, legacy_cursor=legacy)  # 静默与短保留同时生效时采集
        session.publish(hide_dot=False, retention=1024)
        future.result()
    receiver.stop()
    final = session.desk()
    write_names = set(record_names(session, 'write'))
    return {
        'scene': 'combo', 'baseline_writes_moves': BASELINE,
        'triage_combo': triage_combo,
        'evidence': {
            'legacy_cursor': legacy,
            'stale_axis': {'http': status410, 'retention_first': body410['first'],
                           'error': body410['error']},
            'lagging_consumer': lag_probe,
            'silence_axis': {'dot_file_present_without_event': dot_present,
                             'explicit_probe_delivered': True,
                             'dot_name_absent_from_feed': '.组合驻留' not in write_names,
                             'explicit_name_in_feed': '组合显式探针' in write_names},
            'two_independent_gaps': True,
            'receiver': receiver.evidence(),
            'press_files': press_ground_truth(session, ['组合']),
            'same_process': same_process(initial, final),
            'process': final['process'],
        },
        'action': '两条线分别处置：按 first-1 重同步游标，并发布 hide_dot=false 新代次；最后重扫名字集合',
        'continue_after': '完成重同步且策略复原后，接收方从新游标续读，后续移动与显式写入正常交付',
        'remaining_gap': '同时存在两类缺口：淘汰序号区间的历史缺口 + 静默窗口的纯隐藏名缺口，均须独立销账',
        'checks': [
            check('位置轴：旧游标返回 410 并给出保留线',
                  status410 == 410 and body410['first'] > legacy + 1),
            check('掉队消费者在静默窗口内收到 410 并按保留线重同步续读',
                  lag_probe['possible'] and lag_probe['resume']['http'] == 200, lag_probe),
            check('静默轴：隐藏文件存在但无对应写入事件',
                  dot_present and '.组合驻留' not in write_names),
            check('静默轴：同窗口显式探针仍交付', '组合显式探针' in write_names),
            check('两轴证据互不掩盖：410 与静默在同一次分诊中同时可见',
                  triage_combo['legacy_cursor_probe']['http'] == 410
                  and triage_combo['hide_dot'] is True),
            check('主接收方全程未掉队，192 次旁路移动一次不少且文件全部落地',
                  receiver.kinds.get('move') == BASELINE and not receiver.resyncs
                  and press_ground_truth(session, ['组合']) == BASELINE,
                  receiver.evidence()),
            check('全程同一进程', same_process(initial, final)),
        ],
    }


# ---------- 现场五：误操作（HTTP 成功不等于覆盖恢复） ----------

def misop(session):
    initial = session.desk()
    reserve = session.base / 'reserve'
    retired = session.base / 'retired'
    replacement = session.base / 'reserve-new'
    original = root_card(initial, 'reserve')
    receiver = Receiver(session)
    receiver.start()
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = start_load(session, pool, '误操', hidden=True)

        # 1) 失联后、身份未确认时尝试重接：路径不存在，HTTP 明确拒绝。
        reserve.rename(retired)
        session.wait(lambda: not root_card(session.desk(), 'reserve')['attached'])
        absent_status, absent_body = call(session, '/v1/reattach',
                                          {'root': 'reserve', 'coverage': 1})

        # 2) 建一个全新空目录冒充原路径，重接返回 200——但身份已经换了。
        reserve.mkdir()
        forged = fs_identity(reserve)
        ok_status, ok_body = call(session, '/v1/reattach',
                                  {'root': 'reserve', 'coverage': 1})
        desk_after_forgery = session.desk()
        forged_card = root_card(desk_after_forgery, 'reserve')
        identity_mismatch = (forged_card['device'], forged_card['inode']) != \
                            (original['device'], original['inode'])

        # 3) 已连接后再拿旧覆盖号重接，必须 409，响应体回带当前真实状态。
        stale_status, stale_body = call(session, '/v1/reattach',
                                        {'root': 'reserve', 'coverage': 1})

        # 4) 正确补救：摘掉冒充目录、原目录归位，按当前覆盖号重接回原身份。
        reserve.rename(replacement)                  # 冒充目录被移走，再次 coverage_lost
        session.wait(lambda: not root_card(session.desk(), 'reserve')['attached'])
        retired.rename(reserve)                      # 原始 dev/inode 归位
        recovered_status, recovered = call(session, '/v1/reattach',
                                           {'root': 'reserve', 'coverage': 2})
        session.write('reserve', '身份复原探针')
        wait_record(session, '身份复原探针', coverage=3)
        future.result()
    receiver.stop()
    final = session.desk()
    final_card = root_card(final, 'reserve')
    return {
        'scene': 'misop', 'baseline_writes_moves': BASELINE,
        'triage': triage(session),
        'evidence': {
            'original_identity': {'device': original['device'], 'inode': original['inode']},
            'reattach_while_path_absent': {'http': absent_status, 'errno': absent_body.get('errno'),
                                           'error': absent_body['error']},
            'forged_directory_identity': forged,
            'reattach_http_success_but_identity_changed': {
                'http': ok_status, 'responded_root': ok_body,
                'desk_root': forged_card,
                'success_is_not_coverage_proof': ok_status == 200 and identity_mismatch},
            'stale_coverage_rejected': {'http': stale_status, 'error': stale_body['error'],
                                        'current_in_body': stale_body.get('root')},
            'proper_recovery': {'http': recovered_status, 'root': recovered},
            'identity_restored': (final_card['device'], final_card['inode']) ==
                                 (original['device'], original['inode']),
            'coverage_progression': [original['coverage'], forged_card['coverage'], final_card['coverage']],
            'receiver': receiver.evidence(),
            'press_files': press_ground_truth(session, ['误操']),
            'same_process': same_process(initial, final),
            'process': final['process'],
        },
        'action': '只认 dev+inode 与失联前一致且 coverage_lost/coverage_opened 序号衔接；200 响应先核对身份再采信',
        'continue_after': '原身份复接（覆盖号 3）后新事件续交；旁路 192 次写移全程由同一进程交付',
        'remaining_gap': '冒充目录存活期间与原身份目录缺口，200 不能销账',
        'checks': [
            check('路径缺席时重接被 409 拒绝（成功响应不可能在此时产生）',
                  absent_status == 409 and absent_body.get('errno') == 2),
            check('冒充目录重接虽返回 200，但 inode 已变，不能视为原覆盖恢复',
                  ok_status == 200 and identity_mismatch,
                  {'original_inode': original['inode'], 'forged_inode': forged_card['inode']}),
            check('200 响应体与 desk 一致但两者都显示新身份（HTTP 成功不是身份凭据）',
                  ok_body['inode'] == forged_card['inode'] and ok_body['coverage'] == 2),
            check('已连接后用旧覆盖号重接被 409，且响应体回带当前真实根状态',
                  stale_status == 409 and stale_body.get('root', {}).get('coverage') == 2),
            check('正确补救后 dev/inode 复原为原身份，覆盖号走到 3',
                  recovered_status == 200 and final_card['coverage'] == 3
                  and (final_card['device'], final_card['inode']) ==
                  (original['device'], original['inode'])),
            check('两次 coverage_lost / coverage_opened 均落账且覆盖号衔接',
                  receiver.kinds.get('coverage_lost') == 2
                  and receiver.kinds.get('coverage_opened') == 2),
            check('旁路 192 次移动全程持续交付',
                  receiver.kinds.get('move') == BASELINE
                  and press_ground_truth(session, ['误操']) == BASELINE),
            check('全程同一进程', same_process(initial, final)),
        ],
    }


SCENES = {'stale': stale, 'lost': lost, 'hidden': hidden,
          'combo': combo, 'misop': misop}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scenes', nargs='*',
                        help='默认按序复演全部五个现场，可选：' + '、'.join(SCENES))
    args = parser.parse_args()
    selected = args.scenes or list(SCENES)
    unknown = [name for name in selected if name not in SCENES]
    if unknown:
        parser.error(f"未知现场 {unknown}，可选：{', '.join(SCENES)}")
    started = time.monotonic()
    failures = []
    for name in selected:
        scene_began = time.monotonic()
        with Session() as session:
            result = SCENES[name](session)
        result['scene_elapsed_ms'] = round((time.monotonic() - scene_began) * 1000, 1)
        passed = sum(1 for item in result['checks'] if item['pass'])
        result['check_summary'] = {'passed': passed, 'total': len(result['checks'])}
        failures.extend(f"{name}:{item['name']}" for item in result['checks'] if not item['pass'])
        print(json.dumps(result, ensure_ascii=False), flush=True)
    print(json.dumps({'scene': 'summary', 'scenes': selected,
                      'total_elapsed_ms': round((time.monotonic() - started) * 1000, 1),
                      'failures': failures},
                     ensure_ascii=False), flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
