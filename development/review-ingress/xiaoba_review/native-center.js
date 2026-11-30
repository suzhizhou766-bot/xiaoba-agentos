'use strict';
(() => {
  const parent = document.getElementById('viewReview');
  if (!parent) return;

  const reviewTypes = {
    new_experience: '新经验', revalidation: '复验', reuse_change: '复用改动',
    release: '发布审查', release_acceptance: '发布验收', audit: '技术审查',
  };
  const candidateStates = {
    pending: '待价值评分', pending_delivery_review: '待初审', revision_requested: '待修改',
    delivery_approved: '已初审', delivery_rejected: '初审未采用',
    pending_final_review: '终审发布待完成', final_rejected: '终审未采用',
    publication_failed: '发布失败 · 待处理', revalidation_required: '待重新验证',
    published: '已发布', retired: '已退役',
  };
  const decisionStages = {delivery: '初审', final: '终审'};
  const decisionLabels = {approve: '通过', revise: '退回修改', reject: '不采用', retire: '退役'};
  const verdictLabels = {PASS: '通过', FAIL: '未通过', NEEDS_INFO: '需补材料'};
  const formatter = new Intl.DateTimeFormat('zh-CN', {dateStyle: 'medium', timeStyle: 'short', hour12: false});

  function element(tag, text = '', className = '') {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function link(text, href, focusId) {
    const node = element('a', text);
    node.href = href;
    node.style.color = 'var(--accent)';
    if (focusId) node.dataset.materialFocus = focusId;
    return node;
  }

  function formatTime(seconds) {
    const instant = new Date(Number(seconds) * 1000);
    return seconds != null && !Number.isNaN(instant.getTime()) ? formatter.format(instant) : '时间未记录';
  }

  function decisionsIn(packets) {
    const decisions = new Map();
    for (const packet of packets) {
      for (const decision of packet.decisions) decisions.set(decision.id, decision);
    }
    return [...decisions.values()].sort((a, b) => b.created_at - a.created_at);
  }

  function decisionText(decision) {
    return `${decisionStages[decision.stage] || '裁决'}${decisionLabels[decision.decision] || '已记录'}`;
  }

  function verdictText(packet) {
    return packet.verdicts.map(({reviewer_id, verdict, score}) => {
      const label = verdictLabels[verdict] || verdict || '结论未标注';
      return `${reviewer_id ? reviewer_id + ' ' : ''}${label}${Number.isFinite(score) ? ' ' + score + ' 分' : ''}`;
    }).join(' · ');
  }

  function groupBy(items, identify) {
    const groups = new Map();
    for (const item of items) {
      const id = identify(item);
      if (!groups.has(id)) groups.set(id, []);
      groups.get(id).push(item);
    }
    return groups;
  }

  const panel = element('section', '', 'panel');
  const heading = element('h2', 'Agent 池 · 独立审查材料');
  heading.id = 'openReviewMaterialsTitle';
  panel.setAttribute('aria-labelledby', heading.id);
  const head = element('div', '', 'panel-head');
  head.append(heading, element('div', '', 'spacer'), link('查看全部任务卡与回执', '/open-review'));
  const message = element('p', '正在读取审查材料…', 'foot');
  message.setAttribute('role', 'status');
  message.style.margin = '10px 18px';
  const content = element('div');
  content.style.overflowWrap = 'anywhere';
  panel.append(head, message, content);
  parent.prepend(panel);

  function requestLink(packet, focusId) {
    return link('查看任务卡与回执', '/open-review?request=' + encodeURIComponent(packet.request_id), focusId);
  }

  function originalCardLink(packet, focusId, primary = false) {
    if (!packet.candidate_id || !packet.candidate_status || !packet.same_version ||
        !['review', 'view'].includes(packet.candidate_action) || !/^[0-9a-f]{64}$/.test(packet.candidate_sha256)) return null;
    const review = packet.candidate_action === 'review';
    const actions = review || packet.candidate_status === 'delivery_approved';
    const label = review ? '进入原卡裁决' : actions ? '查看原卡可用操作' : '查看原卡与裁决结果';
    const url = '/?candidate=' + encodeURIComponent(packet.candidate_id) + '&sha=' + packet.candidate_sha256
      + '&focus=' + (actions ? 'decisions' : 'candidate') + '#review';
    const anchor = link(label, url, focusId);
    if (primary && actions) {
      anchor.className = 'btn primary';
      anchor.style.color = '';
      anchor.style.textDecoration = 'none';
    }
    return anchor;
  }

  function renderGroup(packets, groupId) {
    const latest = packets.find(packet => packet.same_version) || packets[0];
    const candidate = packets.find(packet => packet.candidate_status);
    const decisions = decisionsIn(packets.filter(packet => packet.candidate_sha256 === latest.candidate_sha256));
    const row = element('article');
    row.dataset.materialRow = groupId;
    row.style.cssText = 'display:grid;gap:6px;padding:12px 18px;border-top:1px solid var(--line)';
    const first = element('div');
    const kind = reviewTypes[latest.review_type] || '独立审查';
    first.style.cssText = 'display:flex;flex-wrap:wrap;align-items:baseline;gap:5px 10px';
    first.append(element('strong', candidate?.title || latest.title || latest.candidate_id || '审查任务'));
    first.append(element('span', kind, 'foot'));
    if (candidate) {
      const state = candidateStates[candidate.candidate_status];
      if (state) first.append(element('span', '原候选 · ' + state, 'pill'));
      if (!latest.same_version) first.append(element('span', '旧版材料', 'pill idle'));
    }
    row.append(first);
    row.append(element('div', ['双审回执', formatTime(latest.ack_at), verdictText(latest)].filter(Boolean).join(' · '), 'foot'));
    if (decisions.length) {
      const decision = decisions[0];
      row.append(element('div', `该正文版本最近裁决 · ${decisionText(decision)} · ${formatTime(decision.created_at)}`, 'foot'));
    }

    const links = element('div');
    links.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px 14px';
    const original = originalCardLink(latest, 'candidate:' + groupId, true);
    if (original) links.append(original);
    links.append(requestLink(latest, 'latest:' + groupId));
    row.append(links);
    if (latest.candidate_action_reason) {
      row.append(element('div', latest.candidate_action_reason, 'foot'));
    } else if (!candidate) {
      row.append(element('div', '没有关联的原经验卡。可打开任务卡查看审查意见。', 'foot'));
    } else if (!latest.same_version) {
      row.append(element('div', '这份材料归属旧版正文。请在对应任务卡中查看当时的审查意见。', 'foot'));
    } else if (!original) {
      row.append(element('div', '缺少可核对的正文版本。请从任务卡查看审查意见。', 'foot'));
    }

    const history = element('details');
    history.dataset.materialGroup = groupId;
    const summary = element('summary', `材料与裁决记录（${packets.length} 份材料）`);
    summary.dataset.materialFocus = 'history:' + groupId;
    history.append(summary);
    const timeline = element('ul');
    timeline.style.cssText = 'margin:8px 0;padding-inline-start:20px';
    for (const packet of packets) {
      const material = element('li');
      const scope = candidate ? (packet.same_version ? '此版材料' : '旧版材料') : '审查材料';
      const version = packet.plan_revision == null ? '' : `第 ${packet.plan_revision} 版任务卡`;
      const fingerprint = packet.candidate_sha256 ? `候选正文 ${packet.candidate_sha256.slice(0, 8)}` : '';
      material.append(element('div', [
        formatTime(packet.ack_at), scope,
        version, fingerprint, verdictText(packet),
      ].filter(Boolean).join(' · '), 'foot'));
      const original = originalCardLink(packet, 'original:' + packet.packet_id);
      if (original) material.append(original, document.createTextNode(' · '));
      material.append(requestLink(packet, 'packet:' + packet.packet_id));
      timeline.append(material);
    }
    history.append(timeline);
    const hasDecisions = packets.some(packet => packet.decisions.length);
    if (hasDecisions) {
      const versions = groupBy(packets, packet => packet.candidate_sha256);
      const records = element('ul');
      records.style.cssText = 'margin:6px 0;padding-inline-start:20px';
      for (const [fingerprint, entries] of versions) {
        for (const decision of decisionsIn(entries)) {
          const version = fingerprint ? `正文 ${fingerprint.slice(0, 8)} · ` : '';
          const record = element('li', `${version}${decisionText(decision)} · ${formatTime(decision.created_at)}`, 'foot');
          if (decision.note) {
            const note = element('div', decision.note);
            note.style.whiteSpace = 'pre-wrap';
            record.append(note);
          }
          records.append(record);
        }
      }
      history.append(element('div', '候选裁决按正文版本记录', 'foot'), records);
    }
    row.append(history);
    return row;
  }

  function render(materials) {
    const openGroups = new Set(Array.from(content.querySelectorAll('details[open]'), node => node.dataset.materialGroup));
    const focused = content.contains(document.activeElement) ? document.activeElement : null;
    const focusId = focused?.dataset.materialFocus;
    const focusedGroup = focused?.closest('[data-material-row]')?.dataset.materialRow;
    const groups = groupBy(materials, packet => JSON.stringify([packet.candidate_id, packet.review_type]));
    const rows = Array.from(groups, ([groupId, packets]) => renderGroup(packets, groupId));
    content.replaceChildren(...rows);
    for (const details of content.querySelectorAll('details')) {
      details.open = openGroups.has(details.dataset.materialGroup);
    }
    if (focusId) {
      const targets = Array.from(content.querySelectorAll('[data-material-focus]'));
      const target = targets.find(node => node.dataset.materialFocus === focusId)
        || targets.find(node => node.dataset.materialFocus === 'history:' + focusedGroup);
      target?.focus({preventScroll: true});
    }
  }

  let previous = null;
  let loading = false;
  const visible = () => !parent.hidden && !document.hidden;
  function showMessage(text) {
    if (message.textContent !== text) message.textContent = text;
    message.hidden = !text;
  }

  async function refresh() {
    if (!visible() || loading) return;
    loading = true;
    try {
      const response = await fetch('/api/open-review/materials', {cache: 'no-store'});
      if (!response.ok) throw new Error('材料接口暂不可用');
      const {ok, materials} = await response.json();
      if (!ok || !Array.isArray(materials)) throw new Error('材料格式有误');
      if (!visible()) return;
      const fingerprint = JSON.stringify(materials);
      if (fingerprint !== previous) {
        render(materials);
        previous = fingerprint;
      }
      showMessage(materials.length ? '' : '暂无已收齐的独立审查材料。');
    } catch {
      if (visible()) showMessage(previous === null ? '暂时无法读取审查材料，稍后会自动重试。' : '审查材料刷新失败，当前显示上次读取的结果。');
    } finally {
      loading = false;
    }
  }
  new MutationObserver(refresh).observe(parent, {attributes: true, attributeFilter: ['hidden']});
  document.addEventListener('visibilitychange', refresh);
  document.getElementById('rcRefresh')?.addEventListener('click', refresh);
  setInterval(refresh, 5000);
  refresh();
})();
