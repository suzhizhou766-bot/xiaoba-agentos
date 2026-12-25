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
  const revisionStates = {
    awaiting_body: '待补正文', awaiting_review: '待审查', pending: '待复用改动终审',
    stale: '版本已过期', approved: '已通过', rejected: '未采用', withdrawn: '已撤回',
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
    if (!['number', 'string'].includes(typeof seconds) || !(Number(seconds) > 0)) return '时间未记录';
    const instant = new Date(Number(seconds) * 1000);
    return !Number.isNaN(instant.getTime()) ? formatter.format(instant) : '时间未记录';
  }

  function hasVersion(value) {
    return typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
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
    return packet.verdicts.map(({reviewer_id, reviewer_name, verdict, score}) => {
      const id = String(reviewer_id || '');
      const fallback = id.length > 16 ? id.slice(0,8) + '…' : id;
      const name = reviewer_name || fallback || '编号未知';
      const label = verdictLabels[verdict] || verdict || '结论未标注';
      return `${name + ' '}${label}${Number.isFinite(score) ? ' ' + score + ' 分' : ''}`;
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
  function isClosed(packet) {
    return packet.review_type === 'reuse_change'
      ? ['approved','rejected','withdrawn'].includes(packet.candidate_status)
      : ['published','retired','delivery_rejected','final_rejected'].includes(packet.candidate_status);
  }
  function inactive(packet) {
    return packet.current === false ||
      (packet.request_state != null && packet.request_state !== 'submitted');
  }

  function comparable(packet) {
    return hasVersion(packet.candidate_sha256) && packet.version_comparable !== false;
  }

  function nextStep(packet) {
    const status = packet.candidate_status;
    const needsInfo = (packet.verdicts || []).some(vote => vote.verdict === 'NEEDS_INFO');
    const bindable = !!packet.candidate_id && !!status && packet.same_version
      && ['review', 'view'].includes(packet.candidate_action)
      && comparable(packet);
    if (!bindable) {
      if (!packet.candidate_id || !status) {
        return {label: '缺材料', actor: '你', actionable: false, button: null, text: needsInfo
          ? '独立审查给出「需补材料」：请打开任务卡查看缺口，补齐后重新送审。'
          : '没有可定位的原经验卡：请打开任务卡查看审查意见。'};
      }
      if (!comparable(packet)) {
        return {label: isClosed(packet) ? '已办结 · 版本待核对' : '版本待核对', actor:'只读',
          actionable:false, button:null, text:'缺少有效摘要，无法判断正文是否同版。请在审查任务中核对。'};
      }
      if (!packet.same_version) {
        if (isClosed(packet)) {
          return {label:'已办结 · 旧版材料',actor:'只读',actionable:false,review:false,button:null,
            text:'原卡已办结。这份回执对应旧版正文，只能回看当时的材料。'};
        }
        return {label: '旧版材料', actor: '你', actionable: false, button: null,
          text: '这份材料对应旧版正文，原卡已改版：仅查看当时的回执，不能据此裁决当前正文。'};
      }
      return {label: '缺材料', actor: '你', actionable: false, button: null,
        text: '缺少可核对的正文版本：请从任务卡查看审查意见。'};
    }
    if (isClosed(packet)) {
      if (inactive(packet)) {
        return {label:'已办结 · 历史回执',actor:'只读',actionable:false,review:false,button:'查看同版原卡',
          text:'原卡已办结。该审查请求已失效或已替代，回执仅供查看。'};
      }
      return {label:'已办结',actor:'—',actionable:false,review:false,button:'查看原卡与裁决结果',
        text:'该候选已有结论，可回看裁决记录。'};
    }
    if (inactive(packet)) {
      return {label:'历史回执',actor:'只读',actionable:false,review:false,button:'查看同版原卡',
        text:'正文相同，审查请求已失效或已替代。请在原卡核对当前进度。'};
    }
    if (packet.review_type === 'reuse_change' && status !== 'stale') {
      const review = status === 'pending' && packet.candidate_action === 'review';
      return {label:review?'待复用改动终审':'核对复用改动',actor:review?'你':'只读',
        actionable:review,review,button:review?'进入复用改动原卡':'查看复用改动原卡',
        text:'查看复用改动原卡和当轮证据，另行核对当前权限。'};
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
      Object.assign(step, {label: status === 'pending' ? '待价值评分' : '核对原卡',
        actor: status === 'pending' ? '审查节点' : '你', actionable:false, button:'查看原卡',
        text: status === 'pending' ? '请在评分队列查看进度。' : '暂不能确定当前阶段，请查看原卡状态。'});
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


  function requestLink(packet, focusId) {
    return link('查看任务卡与回执', '/open-review?request=' + encodeURIComponent(packet.request_id), focusId);
  }

  function originalCardLink(packet, focusId, primary = false) {
    if (!packet.candidate_id || !packet.candidate_status || !packet.same_version ||
        !['review', 'view'].includes(packet.candidate_action) || !comparable(packet)) return null;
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

  function currentPacket(packets) {
    // Prefer explicit current=true over earlier compatibility rows with no current field.
    return packets.find(p => p.current === true && p.same_version && !inactive(p))
      || packets.find(p => p.same_version && !inactive(p)) || packets.find(p => p.same_version) || packets[0];
  }

  function evidenceHints(row, subject) {
    const v = subject.validation;
    if (subject.review_type === 'reuse_change' || !v?.available) return;
    if (v.disagreement === true) {
      row.append(element('strong','验证意见有分歧 · 逐席核对证据，处理条件以原卡为准'));
    }
    const checks = Array.isArray(v.checks) ? v.checks.filter(x => typeof x === 'string') : [];
    if (checks.length) row.append(element('div','要求核验 · ' + checks.map(k => routeLabels[k] || k).join('、')
      + '。执行范围请核对原始收据。','foot'));
  }

  function renderGroup(packets, groupId) {
    // 同一候选多哈希时，主按钮、下一步文案和回执只认当前同版材料；
    // 旧哈希材料仍完整保留在下方历史里，绝不混用回执或正文。
    const latest = currentPacket(packets);
    const candidate = latest.candidate_status ? latest : packets.find(packet => packet.candidate_status);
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
      const revision = latest.review_type === 'reuse_change';
      const state = (revision ? revisionStates : candidateStates)[candidate.candidate_status];
      if (typeof state === 'string') first.append(element('span', (revision ? '复用改动 · ' : '原候选 · ') + state, 'pill'));
      if (!comparable(latest)) first.append(element('span', '版本待核对', 'pill idle'));
      else if (!latest.same_version) first.append(element('span', '旧版材料', 'pill idle'));
    }
    row.append(first);
    const next = element('div');
    next.dataset.materialNext = groupId;
    next.style.cssText = 'padding:6px 10px;border-left:3px solid var(--accent);background:rgba(0,0,0,.04)';
    next.append(element('strong', `下一步 · ${step.label} · ${step.actor}`));
    next.append(document.createTextNode(`：${step.text}`));
    row.append(next);
    if (subject.same_version && !inactive(subject)) evidenceHints(row,subject);
    if (subject.same_version && inactive(subject) && subject.review_type !== 'reuse_change'
        && ['delivery_approved','pending_final_review'].includes(subject.candidate_status)) {
      const current = validationStep(subject.validation);
      row.append(element('div','原卡当前进度 · ' + current.label + ' · ' + current.actor,'foot'));
    }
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
    } else if (!comparable(latest)) {
      row.append(element('div', '缺少有效摘要，无法核对正文版本。', 'foot'));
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
    history.append(element('div','席位显示已核对来源的当前名称或短编号。原始身份与证据请查看任务回执。','foot'));
    const timeline = element('ul');
    timeline.style.cssText = 'margin:8px 0;padding-inline-start:20px';
    for (const packet of packets) {
      const material = element('li');
      const scope = candidate ? (!comparable(packet) ? '版本待核对' : packet.same_version ? (inactive(packet) ? '同版历史回执' : '此版材料') : '旧版材料') : '审查材料';
      const version = packet.plan_revision == null ? '' : `第 ${packet.plan_revision} 版任务卡`;
      const fingerprint = hasVersion(packet.candidate_sha256) ? `候选正文 ${packet.candidate_sha256.slice(0, 8)}` : '';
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
          const version = hasVersion(fingerprint) ? `正文 ${fingerprint.slice(0, 8)} · ` : '';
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
    const scroll = content.scrollTop;
    const groups = groupBy(materials, p => JSON.stringify([p.candidate_id, p.review_type]));
    const keyOf = p => JSON.stringify([p.candidate_id, p.candidate_sha256]);
    const reminders = overview.cards_with_history_only
      .map(p => ({p, bucket: category(p, true), originalOnly: true}))
      .filter(i => i.bucket === 'mine' || i.bucket === 'waiting');
    const reminderKeys = new Set(reminders.map(item => keyOf(item.p)));
    const items = Array.from(groups, ([id, packets]) => {
      const p = currentPacket(packets);
      const historical = inactive(p) && p.same_version && p.review_type !== 'reuse_change'
        && reminderKeys.has(keyOf(p));
      return {id, packets, p, bucket: historical ? 'reference' : category(p)};
    });
    const gaps = overview.without_materials.map(p => ({p, bucket: category(p, true)}));
    const counts = {mine: 0, waiting: 0, closed: 0, all: items.length + gaps.length + reminders.length};
    const mine = new Set();
    let other = 0;
    for (const item of [...items, ...gaps, ...reminders]) {
      if (item.bucket === 'mine') {
        const p = item.p;
        const action = ['publication_failed','stale'].includes(p.candidate_status) ? p.candidate_status
          : p.review_type === 'reuse_change' ? 'reuse_final'
          : p.candidate_status === 'pending_delivery_review' ? 'review' : p.validation?.state || p.candidate_status;
        item.actionId = JSON.stringify([p.candidate_id,p.candidate_sha256,action]);
        mine.add(item.actionId);
      } else if (item.bucket === 'other') other++;
      else if (item.bucket !== 'reference') counts[item.bucket]++;
    }
    counts.mine = mine.size;
    for (const [key, button] of filters) {
      button.textContent = labels[key] + ' ' + counts[key];
      button.setAttribute('aria-pressed', String(filter === key));
      button.style.cssText = filter === key ? 'background:var(--accent);color:white' : '';
    }
    const frozen = overview.frozen_count;
    freezeJump.textContent = '冻结队列' + (Number.isInteger(frozen) ? ' ' + frozen : '');
    const unique = new Set();
    function include(item) {
      if (filter === 'all') return true;
      if (filter !== item.bucket) return false;
      if (filter !== 'mine') return true;
      if (unique.has(item.actionId)) return false;
      unique.add(item.actionId);
      return true;
    }
    const visibleItems = items.filter(include);
    const missing = gaps.filter(include);
    const originalCards = reminders.filter(include);
    const archived = materials.filter(inactive).length;
    overviewLine.textContent = groups.size + ' 组材料 · ' + materials.length + ' 份回执包 · '
      + archived + ' 包请求已失效或已替代 · ' + gaps.length + ' 个候选无同版材料。'
      + (reminders.length ? '另列 ' + reminders.length + ' 个原卡提醒，旧回执仅供查看。' : '')
      + (other ? '另有 ' + other + ' 项版本或状态待核对，见全部。' : '')
      + '全部按记录计数，换版前后的记录分列。本人动作按同版去重，复用改动终审单列。权限以原卡为准。';
    const rows = [];
    const closed = [];
    const sorted = visibleItems.sort((a,b) => Number(b.bucket === 'mine') - Number(a.bucket === 'mine'));
    for (const {id, packets, bucket} of sorted) {
      (bucket === 'closed' ? closed : rows).push(renderGroup(packets, id));
    }
    if (missing.length) {
      const urgent = missing.filter(i => i.bucket === 'mine');
      const rest = missing.filter(i => i.bucket !== 'mine' && i.bucket !== 'closed');
      closed.push(...missing.filter(i => i.bucket === 'closed').map(i => gapRow(i.p)));
      rows.unshift(...urgent.map(i => gapRow(i.p)));
      if (rest.length) rows.splice(urgent.length + sorted.filter(i => i.bucket === 'mine').length, 0,
        section('missing', '无同版审查材料', rest.map(i => gapRow(i.p))));
    }
    rows.unshift(...originalCards.map(i => originalReminder(i.p)));
    if (closed.length) {
      if (filter === 'closed') rows.push(...closed);
      else rows.push(section('closed', '已办结历史', closed));
    }
    if (!rows.length) {
      const empty = element('p', filter === 'mine' ? '材料区暂无待你处理的同版动作。冻结、评分及原卡请分别核对。'
        : '该筛选下暂无记录。', 'foot');
      empty.style.margin = '12px 18px';
      rows.push(empty);
    }
    content.replaceChildren(...rows);
    for (const details of content.querySelectorAll('details')) {
      details.open = openGroups.has(details.dataset.materialGroup);
    }
    content.scrollTop = scroll;
    if (focusId) {
      const targets = Array.from(content.querySelectorAll('[data-material-focus]'));
      const target = targets.find(n => n.dataset.materialFocus === focusId)
        || targets.find(n => n.dataset.materialFocus === 'history:' + focusedGroup);
      if (target && target.getClientRects?.().length) target.focus({preventScroll: true});
      else filters.get(filter).focus({preventScroll: true});
    }
  }

  function category(p, gap = false) {
    const status = p.candidate_status;
    if (isClosed(p)) return 'closed';
    if (!gap && (!comparable(p) || !p.same_version)) return 'other';
    const bound = typeof p.candidate_id === 'string' && p.candidate_id.trim() && hasVersion(p.candidate_sha256);
    if (!gap && inactive(p)) {
      return ['delivery_approved','pending_final_review','revalidation_required'].includes(status) ? 'waiting' : 'other';
    }
    if (bound && gap && status === 'publication_failed') return 'mine';
    if (bound && !gap && p.candidate_action === 'view' &&
        (status === 'publication_failed' || status === 'stale')) return 'mine';
    if (p.review_type === 'reuse_change') {
      return bound && status === 'pending' && p.candidate_action === 'review' ? 'mine' : 'other';
    }
    if (bound && status === 'pending_delivery_review' && (gap || p.candidate_action === 'review')) return 'mine';
    if (['delivery_approved','pending_final_review','revalidation_required'].includes(status)) {
      const v = p.validation;
      if (bound && (gap || p.candidate_action === 'view') && v?.available === true
          && ['delivery_approved','pending_final_review'].includes(status)
          && (v.state === 'validation_basis_confirmation_required' || (v.ready === true
              && ['ready_for_final','not_required','legacy_manual'].includes(v.state)))) return 'mine';
      return 'waiting';
    }
    return 'other';
  }

  function originalReminder(p) {
    const box = element('div');
    const cid = typeof p.candidate_id === 'string' ? p.candidate_id.trim() : '';
    box.dataset.cardReminder = cid;
    box.style.cssText = 'padding:12px 18px;border-top:1px solid var(--line);display:grid;gap:6px';
    const hint = p.candidate_status === 'publication_failed' ? '发布待处理'
      : p.candidate_status === 'pending_delivery_review' ? '请核对初审条件'
      : p.candidate_status === 'revalidation_required' ? '审查节点需重新验证'
      : validationStep(p.validation).label;
    box.append(element('strong', '原卡提醒 · ' + (cid.slice(0,8) || '编号待核对') + ' · ' + hint),
      element('span','此提醒来自当前原卡。旧审查请求已经结束，仅可回看。','foot'));
    evidenceHints(box,p);
    if (cid && hasVersion(p.candidate_sha256)) {
      box.append(link('核对当前原卡', '/?candidate=' + encodeURIComponent(cid)
        + '&sha=' + p.candidate_sha256 + '&focus=candidate#review', 'reminder:' + cid));
    }
    return box;
  }

  function gapRow(p) {
    const box = element('div');
    const cid = typeof p.candidate_id === 'string' ? p.candidate_id.trim() : '';
    box.dataset.materialGap = cid;
    box.style.cssText = 'padding:12px 18px;border-top:1px solid var(--line);display:grid;gap:5px';
    const status = p.candidate_status;
    const nearest = category(p,true) === 'closed' ? '历史只读'
      : status === 'publication_failed' ? '发布待处理，请核对原卡'
      : status === 'pending_delivery_review' ? '请到原卡核对初审条件'
      : status === 'revalidation_required' ? '审查节点需重新验证'
      : p.validation?.available !== true ? '验证状态待原卡核对' : validationStep(p.validation).label;
    box.append(element('strong','候选 ' + (cid.slice(0,8) || '编号待核对') + ' · ' + (candidateStates[status] || '待核对')),
      element('span','无同版审查材料 · ' + nearest + ' · 登记于 ' + formatTime(p.created_at),'foot'));
    evidenceHints(box,p);
    if (cid && hasVersion(p.candidate_sha256)) {
      box.append(link('核对原卡', '/?candidate=' + encodeURIComponent(p.candidate_id)
        + '&sha=' + p.candidate_sha256 + '&focus=candidate#review', 'gap:' + p.candidate_id));
    }
    return box;
  }

  function section(key, label, rows) {
    const wrap = element('details');
    wrap.dataset.materialGroup = key;
    const summary = element('summary',label + '（' + rows.length + '）');
    summary.dataset.materialFocus = key;
    summary.style.cssText = 'cursor:pointer;font-weight:600;padding:12px 18px;border-top:1px solid var(--line)';
    wrap.append(summary,...rows);
    return wrap;
  }

  function control(label, callback) {
    const button = element('button',label,'btn');
    button.type = 'button';
    button.addEventListener('click',callback);
    return button;
  }

  function jump(targetId) {
    const target = document.getElementById(targetId);
    if (!target) return;
    target.tabIndex = -1;
    target.focus({preventScroll:true});
    target.scrollIntoView({block:'center'});
  }

  let filter = 'all';
  let overview = {materials:[],without_materials:[],cards_with_history_only:[],frozen_count:null};
  const labels = {mine:'待我处理',waiting:'待验证',closed:'已办结历史',all:'全部记录'};
  const filters = new Map();
  const bar = element('div');
  bar.style.cssText = 'display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:12px 18px 4px';
  bar.setAttribute('role','group');
  bar.setAttribute('aria-label','审查材料筛选');
  content.style.maxHeight = 'min(56vh,620px)';
  content.style.overflowY = 'auto';
  content.id = 'openReviewGroups';
  const fold = control('全部收起',() => {
    content.hidden = !content.hidden;
    fold.setAttribute('aria-expanded',String(!content.hidden));
    fold.textContent = content.hidden ? '展开材料' : '全部收起';
  });
  fold.setAttribute('aria-expanded','true');
  fold.setAttribute('aria-controls',content.id);
  for (const [key,label] of Object.entries(labels)) {
    const button = control(label,() => {
      if (stale) return;
      filter = key;
      if (content.hidden) fold.click();
      content.scrollTop = 0;
      render(overview.materials);
    });
    button.dataset.materialFilter = key;
    button.setAttribute('aria-pressed',String(filter === key));
    button.style.cssText = filter === key ? 'background:var(--accent);color:white' : '';
    filters.set(key,button);
    bar.append(button);
  }
  const freezeJump = control('冻结队列',() => jump('rcFrozenTitle'));
  const valueJump = control('待评分队列',() => jump('valueReviewTitle'));
  const overviewLine = element('p','','foot');
  overviewLine.style.cssText = 'margin:6px 18px 12px';
  bar.append(fold,freezeJump,valueJump);
  panel.append(head,bar,overviewLine,message,content);
  parent.prepend(panel);

  let previous = null;
  let loading = false;
  let stale = false;
  let lastSuccess = '';
  const visible = () => !parent.hidden && !document.hidden;
  function showMessage(text) {
    if (message.textContent !== text) message.textContent = text;
    message.hidden = !text;
  }

  function disableOldCards(paused = false) {
    stale = true;
    content.dataset.offline = 'true';
    for (const a of content.querySelectorAll('a[href]')) {
      a.removeAttribute('href');
      a.setAttribute('aria-disabled','true');
      a.className = 'foot';
    }
    for (const button of filters.values()) button.disabled = true;
    freezeJump.textContent = '冻结队列';
    if (paused) {
      showMessage('页面已切换，导航已暂停。返回后将重新核对材料。');
      return;
    }
    showMessage(lastSuccess ? '刷新失败 · 上次成功 ' + lastSuccess + '。原有材料仅供回看，导航已暂停。'
      : '暂时无法读取审查材料，稍后会自动重试。');
  }

  let generation = 0;
  let repeat = false;
  async function refresh() {
    if (!visible()) {
      generation++;
      if (previous !== null) disableOldCards(true);
      return;
    }
    if (loading) {
      repeat = true;
      return;
    }
    const started = generation;
    loading = true;
    try {
      const options = {cache:'no-store'};
      if (typeof AbortSignal !== 'undefined' && AbortSignal.timeout) options.signal = AbortSignal.timeout(8000);
      const response = await fetch('/api/open-review/materials',options);
      if (!response.ok) throw new Error('材料接口暂不可用');
      const {ok, materials, without_materials = [], cards_with_history_only = [], frozen_count = null} = await response.json();
      if (ok !== true || !Array.isArray(materials) || !Array.isArray(without_materials)
          || !Array.isArray(cards_with_history_only))
        throw new Error('材料格式有误');
      if (!visible() || started !== generation) return;
      const next = {materials,without_materials,cards_with_history_only,frozen_count};
      const fingerprint = JSON.stringify(next);
      if (stale || fingerprint !== previous) {
        overview = next;
        render(materials);
        previous = fingerprint;
      }
      stale = false;
      content.dataset.offline = 'false';
      for (const button of filters.values()) button.disabled = false;
      lastSuccess = new Date().toLocaleString('zh-CN',{hour12:false});
      showMessage('');
    } catch {
      if (visible() && started === generation) disableOldCards();
    } finally {
      loading = false;
      if (repeat) {
        repeat = false;
        if (visible()) refresh();
      }
    }
  }
  new MutationObserver(refresh).observe(parent, {attributes: true, attributeFilter: ['hidden']});
  document.addEventListener('visibilitychange', refresh);
  document.getElementById('rcRefresh')?.addEventListener('click', refresh);
  setInterval(refresh, 5000);
  refresh();
})();
