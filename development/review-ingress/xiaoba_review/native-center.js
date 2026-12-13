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

  // 后端 candidate_action 是能否在原卡操作的唯一授权依据；这里只说明下一步并导航，
  // 不在此页批准、退回或发布任何经验，避免把查看入口误当成裁决入口。
  const actionableStatuses = new Set([
    'delivery_approved', 'revalidation_required', 'pending_final_review',
    'publication_failed', 'stale',
  ]);
  const routeLabels = {
    real_task_acceptance: '真实任务证据路线',
    sandbox: '隔离沙箱路线',
    combined: '真实任务证据 + 隔离沙箱路线',
  };
  function validationStep(validation) {
    if (!validation || validation.available !== true || !validation.state) {
      return {label: '核对原卡', actor: '你', actionable: false, button: '查看原卡与裁决结果',
        text: '材料投影没有可靠的验证状态：请打开原卡核对当前阶段与可用操作，本页不作推断。'};
    }
    const route = routeLabels[validation.route]
      || (validation.kind === 'legacy' ? '旧流程人工裁决' : validation.kind === 'rule' ? '偏好/规则人工裁决' : '');
    const suffix = route ? `（${route}）` : '';
    const reason = (validation.reasons || [])[0] ? ' 原因：' + validation.reasons[0] : '';
    if (validation.ready === true && validation.state === 'ready_for_final') {
      return {label: '具备终审条件', actor: '你', actionable: true, button: '查看原卡终审操作',
        text: `验证已通过${suffix}：请在原卡完成终审，通过后才会发布经验。`};
    }
    if (validation.ready === true && ['not_required', 'legacy_manual'].includes(validation.state)) {
      return {label: '可终审 · 人工裁决', actor: '你', actionable: true, button: '查看原卡终审操作',
        text: `两次人工裁决${suffix}已具备条件：请在原卡完成终审，本页不替代你的决定。`};
    }
    if (validation.state === 'awaiting_trial') {
      // experience_workflow: no records / no linked trial task, rounds_used=0, trials=[].
      const used = Number.isFinite(validation.rounds_used) ? validation.rounds_used : 0;
      const linked = Number.isFinite(validation.trial_count) ? validation.trial_count : 0;
      return {label: '待关联 / 待启动', actor: '审查节点', actionable: true, button: '查看原卡验证入口',
        text: `尚未关联或启动隔离验证任务${suffix}：已用 ${used} 轮、关联任务 ${linked} 项；请到原卡核对验证任务，本页不视为验证中。`};
    }
    if (validation.state === 'trial_running') {
      return {label: '验证中', actor: '审查节点', actionable: true, button: '查看原卡验证进度',
        text: `隔离验证正在执行${suffix}：请到原卡查看验证任务与回执；本页不视为可终审。`};
    }
    if (validation.state === 'validation_paused') {
      return {label: '已暂停', actor: '审查节点 / 你', actionable: true, button: '查看原卡暂停原因',
        text: `验证已暂停${suffix}：${reason || '请到原卡查看暂停原因'}；恢复前不能当作验证通过或验证中。`};
    }
    if (validation.state === 'validation_basis_confirmation_required') {
      return {label: '待用户确认依据', actor: '你', actionable: true, button: '查看原卡确认入口',
        text: `验证证据已就绪，但方法主张分类、核验路线与真实任务证据适用范围待你确认${suffix}；请到原卡确认，本页不视为可终审或待关联。`};
    }
    if (validation.state === 'awaiting_evidence') {
      return {label: '待补材料', actor: '作者 / 你', actionable: true, button: '查看原卡补材料要求',
        text: `结构化方法主张或核验类别尚未齐备${suffix}：请到原卡查看补材料要求。${reason}`};
    }
    if (validation.state === 'application_delivery_required') {
      return {label: '待应用验收证据', actor: '你', actionable: true, button: '查看原卡证据要求',
        text: `实际应用或成品验收证据待补齐${suffix}：请到原卡查看要求。${reason}`};
    }
    if (['trial_failed', 'validation_route_conflict', 'content_drift', 'validation_basis_revoked',
         'invalid_event_chain', 'invalid_validation_basis', 'invalid_schema'].includes(validation.state)) {
      return {label: '验证受阻', actor: '你', actionable: true, button: '查看原卡阻塞原因',
        text: `当前验证状态为「${validation.state}」${suffix}：请先到原卡核对原因，不能在本页当作可终审。${reason}`};
    }
    return {label: '核对原卡', actor: '你', actionable: false, button: '查看原卡与裁决结果',
      text: `验证状态「${validation.state}」${suffix}本页未定义处理文案：请打开原卡核对当前阶段与可用操作。`};
  }
  function nextStep(packet) {
    const status = packet.candidate_status;
    const needsInfo = (packet.verdicts || []).some(vote => vote.verdict === 'NEEDS_INFO');
    const bindable = !!packet.candidate_id && !!status && packet.same_version
      && ['review', 'view'].includes(packet.candidate_action)
      && /^[0-9a-f]{64}$/.test(packet.candidate_sha256 || '');
    if (!bindable) {
      if (!packet.candidate_id || !status) {
        return {label: '缺材料', actor: '你', actionable: false, button: null, text: needsInfo
          ? '独立审查给出「需补材料」：请打开任务卡查看缺口，补齐后重新送审。'
          : '没有可定位的原经验卡：请打开任务卡查看审查意见。'};
      }
      if (!packet.same_version) {
        return {label: '旧版材料', actor: '你', actionable: false, button: null,
          text: '这份材料对应旧版正文，原卡已改版：仅查看当时的回执，不能据此裁决当前正文。'};
      }
      return {label: '缺材料', actor: '你', actionable: false, button: null,
        text: '缺少可核对的正文版本：请从任务卡查看审查意见。'};
    }
    if (packet.candidate_action === 'review') {
      return {review: true, actionable: true, label: '待初审', actor: '你', button: '进入原卡裁决',
        text: '请到原卡核对正文，再作初审（通过／需要修改／不予采用）。'};
    }
    if (status === 'delivery_approved' || status === 'pending_final_review') {
      return Object.assign({review: false}, validationStep(packet.validation));
    }
    const step = {review: false, actionable: actionableStatuses.has(status)};
    if (status === 'revalidation_required') {
      Object.assign(step, {label: '待重新验证', actor: '审查节点', button: '查看原卡可用操作',
        text: '原卡要求重新验证：查看要求与当前操作，不要在本页把它当作已通过。'});
    } else if (status === 'stale') {
      Object.assign(step, {label: '已过期 · 版本变化', actor: '你', button: '查看原卡可用操作',
        text: '复用改动原卡版本已变化：查看版本差异与当前操作，旧材料仅作证据。'});
    } else if (status === 'publication_failed') {
      Object.assign(step, {label: '发布待处理', actor: '你', button: '查看原卡可用操作',
        text: '终审已通过但发布未完成：请在原卡查看发布进度与当前操作。'});
    } else if (status === 'revision_requested') {
      Object.assign(step, {label: '待修改', actor: '作者', button: '查看原卡与裁决结果',
        text: '已退回作者修改：可在原卡查看退回意见，修改版重新送审后再裁决。'});
    } else {
      Object.assign(step, {label: '已办结', actor: '—', button: '查看原卡与裁决结果',
        text: '该候选已有结论：请在原卡查看完整裁决记录；本页不提供操作入口。'});
    }
    if (needsInfo) step.text += ' 本次双审含「需补材料」结论，完整证据见下方材料记录。';
    return step;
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
    const step = nextStep(packet);
    const url = '/?candidate=' + encodeURIComponent(packet.candidate_id) + '&sha=' + packet.candidate_sha256
      + '&focus=' + (step.actionable ? 'decisions' : 'candidate') + '#review';
    const anchor = link(step.button || '查看原卡与裁决结果', url, focusId);
    if (primary && step.actionable) {
      anchor.className = 'btn primary';
      anchor.style.color = '';
      anchor.style.textDecoration = 'none';
    }
    return anchor;
  }

  function renderGroup(packets, groupId) {
    // 同一候选多哈希时，主按钮、下一步文案和回执只认当前同版材料；
    // 旧哈希材料仍完整保留在下方历史里，绝不混用回执或正文。
    const latest = packets.find(packet => packet.same_version) || packets[0];
    const candidate = packets.find(packet => packet.candidate_status);
    const subject = latest;
    const step = nextStep(subject);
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
    const next = element('div');
    next.dataset.materialNext = groupId;
    next.style.cssText = 'padding:6px 10px;border-left:3px solid var(--accent);background:rgba(0,0,0,.04)';
    next.append(element('strong', `下一步 · ${step.label} · ${step.actor}`));
    next.append(document.createTextNode(`：${step.text}`));
    row.append(next);
    row.append(element('div', ['双审回执', formatTime(latest.ack_at), verdictText(latest)].filter(Boolean).join(' · '), 'foot'));
    if (decisions.length) {
      const decision = decisions[0];
      row.append(element('div', `该正文版本最近裁决 · ${decisionText(decision)} · ${formatTime(decision.created_at)}`, 'foot'));
    }

    const links = element('div');
    links.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px 14px';
    const original = originalCardLink(subject, 'candidate:' + groupId, true);
    if (original) links.append(original);
    links.append(requestLink(latest, 'latest:' + groupId));
    row.append(links);
    if (subject.candidate_action_reason) {
      row.append(element('div', '原卡提示：' + subject.candidate_action_reason, 'foot'));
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
