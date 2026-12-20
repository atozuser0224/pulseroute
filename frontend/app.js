(function () {
  'use strict';

  var state = null;
  var scenarios = [];
  var adherenceItems = [];
  var adherenceBannerDismissedKey = '';
  var habitsData = null;
  var habitsSignature = '';
  var habitsRenderedSignature = '';
  var activeNav = 'schedule';
  var timelineMode = 'diff';

  function localDateStr(dateObj) {
    var d = dateObj || new Date();
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
  }

  function pad2(n) {
    return n < 10 ? '0' + n : String(n);
  }

  var TODAY = localDateStr(new Date());
  var selectedDate = TODAY;
  var unreadOrbCount = 0;
  var viewYear = parseInt(TODAY.slice(0, 4), 10);
  var viewMonth = parseInt(TODAY.slice(5, 7), 10);
  var monthDrawerOpen = false;
  var expandedBlockId = null;
  var editingBlockId = null;
  var editingLatLng = null;
  var editingPlaceSelected = null;
  var editingOriginalLocation = '';
  var locationSearchTimer = null;
  var currentRouteInfo = null;
  var toastTimer = null;
  var toastHideTimer = null;
  var lastStateSignature = '';
  var lastTimelineSig = '';
  var lastTimelineDate = '';
  var navBackStack = [];
  var eventStreamAbort = null;
  var eventStreamRetryTimer = null;
  var eventStreamRetryMs = 1000;
  var eventStreamAuthBlocked = false;
  var geoPollTimer = null;
  var routeTabCache = {};
  var routeTabKey = '';
  var routeTabPaintedKey = '';
  var routeTabFetchSeq = 0;
  var routeTabInFlightKey = '';
  var routeTabInFlightTs = 0;
  var naverPreloadStarted = false;

  function isToday(dateStr) {
    return dateStr === TODAY;
  }

  function esc(val) {
    return String(val || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function showToast(msg) {
    var el = document.getElementById('toast');
    if (!el) return;
    var dock = document.getElementById('approval-dock');
    var frame = document.querySelector('.mobile-frame');
    var raised = !!(dock && !dock.classList.contains('hidden'));
    el.style.bottom = '';
    if (raised && frame) {
      var frameBottom = frame.getBoundingClientRect().bottom;
      var dockTop = dock.getBoundingClientRect().top;
      el.style.bottom = Math.max(104, Math.round(frameBottom - dockTop) + 10) + 'px';
    }
    el.textContent = msg;
    el.classList.remove('hidden');
    requestAnimationFrame(function () {
      el.classList.add('is-visible');
    });
    if (toastTimer) clearTimeout(toastTimer);
    if (toastHideTimer) clearTimeout(toastHideTimer);
    toastTimer = setTimeout(function () {
      el.classList.remove('is-visible');
      toastHideTimer = setTimeout(function () {
        el.classList.add('hidden');
      }, 240);
    }, 2500);
  }

  function setBusy(el, busy, busyLabel) {
    if (!el) return;
    if (busy) {
      el.dataset.origText = el.textContent;
      el.disabled = true;
      if (busyLabel) el.textContent = busyLabel;
    } else {
      el.disabled = false;
      if (el.dataset.origText) {
        el.textContent = el.dataset.origText;
        delete el.dataset.origText;
      }
    }
  }

  var _origFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    try {
      var urlStr = typeof input === 'string' ? input : (input && input.url) || '';
      if (urlStr.indexOf('/api/') === 0 || urlStr.indexOf(location.origin + '/api/') === 0) {
        var tok = '';
        try { tok = localStorage.getItem('haru_auth_token') || ''; } catch (_e) {}
        if (tok) {
          var nextInit = Object.assign({}, init || {});
          var hdrs = new Headers(nextInit.headers || {});
          if (!hdrs.has('Authorization')) hdrs.set('Authorization', 'Bearer ' + tok);
          nextInit.headers = hdrs;
          return _origFetch(input, nextInit);
        }
      }
    } catch (_e2) {}
    return _origFetch(input, init);
  };

  async function apiGet(url) {
    var r = await fetch(url);
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }

  async function apiPost(url, body) {
    var r = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }

  async function apiPatch(url, body) {
    var r = await fetch(url, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }

  async function apiDelete(url) {
    var r = await fetch(url, { method: 'DELETE' });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }

  function getAdherenceMap() {
    var map = {};
    for (var i = 0; i < adherenceItems.length; i++) {
      var item = adherenceItems[i];
      if (item && item.block_id) map[item.block_id] = item;
    }
    return map;
  }

  function adherenceSignature(items) {
    return (items || []).map(function (it) {
      return [
        it && it.block_id, it && it.status, it && it.delay_minutes, it && it.eta,
        it && it.needs_action ? '1' : '0', it && it.title, it && it.message
      ].join(':');
    }).join('|');
  }

  function setAdherenceItems(items) {
    var next = Array.isArray(items) ? items : [];
    if (adherenceSignature(next) === adherenceSignature(adherenceItems)) return false;
    adherenceItems = next;
    return true;
  }

  async function fetchAdherenceSafe() {
    try {
      var res = await apiGet('/api/adherence');
      return (res && Array.isArray(res.items)) ? res.items : [];
    } catch (_e) {
      return null;
    }
  }

  async function refreshAdherence() {
    var items = await fetchAdherenceSafe();
    if (items === null) return;
    if (setAdherenceItems(items)) renderAll();
  }

  var ADHERENCE_PRIORITY = { MISSED: 3, LATE: 2, AT_RISK: 1 };

  function getPrimaryAdherenceItem() {
    var best = null;
    var bestRank = 0;
    for (var i = 0; i < adherenceItems.length; i++) {
      var item = adherenceItems[i];
      if (!item) continue;
      var rank = ADHERENCE_PRIORITY[item.status] || 0;
      if (!rank) continue;
      if (rank > bestRank || (rank === bestRank && item.needs_action && best && !best.needs_action)) {
        best = item;
        bestRank = rank;
      }
    }
    return best;
  }

  function adherenceBannerKey(item) {
    return [item && item.block_id || '', item && item.status || '', item && item.message || ''].join('|');
  }

  function renderAdherenceBanner() {
    var banner = document.getElementById('adherence-banner');
    var textEl = document.getElementById('adherence-banner-text');
    if (!banner || !textEl) return;
    var item = getPrimaryAdherenceItem();
    if (!item) {
      banner.classList.add('hidden');
      return;
    }
    if (adherenceBannerDismissedKey && adherenceBannerDismissedKey === adherenceBannerKey(item)) {
      banner.classList.add('hidden');
      return;
    }
    var title = String(item.title || '').trim();
    var message = String(item.message || '').trim();
    textEl.textContent = title && message ? (title + ' · ' + message) : (title || message);
    var dot = banner.querySelector('.adherence-dot');
    if (dot) dot.className = 'adherence-dot is-' + String(item.status || '').toLowerCase().replace(/_/g, '-');
    banner.setAttribute('data-status', item.status || '');
    banner.classList.remove('hidden');
  }

  function habitKindLabel(p) {
    if (!p) return '';
    if (p.kind === 'weekly') return '매주 ' + (p.weekday || '') + '요일';
    if (p.kind === 'biweekly') return '격주 ' + (p.weekday || '') + '요일';
    if (p.kind === 'monthly') return '매월 ' + (p.day_of_month || '') + '일';
    return '';
  }

  function habitsSignatureOf(data) {
    if (!data || !Array.isArray(data.patterns)) return '';
    return data.patterns.map(function (p) {
      return [p.pattern_id, p.title, p.kind, p.weekday || '', p.day_of_month || '', p.start_time, p.location_name, p.flexibility, p.occurrences, p.confidence, (p.upcoming || []).length].join(':');
    }).join('|');
  }

  async function fetchHabitsSafe() {
    try {
      var res = await apiGet('/api/habits');
      return (res && Array.isArray(res.patterns)) ? res : { patterns: [], insights: [] };
    } catch (_e) {
      return null;
    }
  }

  function renderHabits() {
    var strip = document.getElementById('habits-strip');
    if (!strip) return;
    var currentSig = habitsSignatureOf(habitsData);
    if (currentSig && currentSig === habitsRenderedSignature && strip.children.length > 0) return;
    habitsRenderedSignature = currentSig;
    var patterns = (habitsData && Array.isArray(habitsData.patterns)) ? habitsData.patterns : [];
    if (!patterns.length) {
      strip.classList.add('hidden');
      strip.innerHTML = '';
      return;
    }
    var shown = patterns.filter(function (p) {
      return p && p.pattern_id && Array.isArray(p.upcoming) && p.upcoming.length;
    }).slice(0, 3);
    if (!shown.length) {
      strip.classList.add('hidden');
      strip.innerHTML = '';
      return;
    }
    var insights = (habitsData && Array.isArray(habitsData.insights)) ? habitsData.insights : [];
    var insightText = insights.length ? String(insights[0].detail || '') : '';
    var html = '<div class="habits-head"><span class="habits-eyebrow">HARU HABITS</span>' +
      '<span class="habits-title">하루가 찾은 습관</span>' +
      (insightText ? '<span class="habits-sub">' + esc(insightText) + '</span>' : '') +
      '</div><div class="habits-list">';
    shown.forEach(function (p) {
      var meta = [
        habitKindLabel(p),
        String(p.start_time || ''),
        String(p.location_name || '장소 미정'),
        String(p.occurrences || 0) + '회 반복'
      ].filter(Boolean).join(' · ');
      var flexLabel = p.flexibility === 'HARD' ? '고정' : '유연';
      html += '<div class="habit-card" data-habit-id="' + esc(p.pattern_id) + '">' +
        '<div class="habit-copy">' +
          '<div class="habit-title-line"><span class="habit-title">' + esc(p.title || '반복 일정') + '</span>' +
          '<span class="habit-flex">' + flexLabel + '</span></div>' +
          '<div class="habit-meta">' + esc(meta) + '</div>' +
          '<div class="habit-when">다음 ' + esc(String((p.upcoming && p.upcoming[0] && p.upcoming[0].date) || '')) +
            ' · 앞으로 ' + (p.upcoming || []).length + '회 제안</div>' +
        '</div>' +
        '<div class="habit-actions">' +
          '<button type="button" class="habit-apply-btn" data-habit-apply="' + esc(p.pattern_id) + '">반복 등록</button>' +
          '<button type="button" class="habit-dismiss-btn" data-habit-dismiss="' + esc(p.pattern_id) + '">무시</button>' +
        '</div>' +
      '</div>';
    });
    html += '</div>';
    strip.innerHTML = html;
    strip.classList.remove('hidden');
    Array.prototype.forEach.call(strip.querySelectorAll('[data-habit-apply]'), function (btn) {
      btn.addEventListener('click', async function () {
        var pid = btn.getAttribute('data-habit-apply');
        if (!pid) return;
        setBusy(btn, true, '등록 중');
        try {
          var res = await apiPost('/api/habits/' + encodeURIComponent(pid) + '/apply', {});
          if (res && res.state) state = res.state;
          if (res && res.habits) habitsData = res.habits;
          renderAll();
          showToast(res && res.created_count ? ('반복 일정 ' + res.created_count + '회를 잡았어요.') : '이미 반영된 습관이에요.');
        } catch (err) {
          if (err && err.message === 'HTTP 404') {
            await refreshHabits();
            if (typeof refreshState === 'function') refreshState(true);
            showToast('이미 하루가 자동으로 반영한 습관이에요.');
          } else {
            showToast('습관 등록 실패: ' + err.message);
          }
        } finally {
          setBusy(btn, false);
        }
      });
    });
    Array.prototype.forEach.call(strip.querySelectorAll('[data-habit-dismiss]'), function (btn) {
      btn.addEventListener('click', async function () {
        var pid = btn.getAttribute('data-habit-dismiss');
        if (!pid) return;
        try {
          var res = await apiPost('/api/habits/' + encodeURIComponent(pid) + '/dismiss', {});
          if (res && res.state) state = res.state;
          if (res && res.habits) habitsData = res.habits;
          renderAll();
          showToast('이 습관 제안은 숨겼어요.');
          refreshHabits();
        } catch (err) {
          showToast('습관 무시 실패: ' + err.message);
        }
      });
    });
  }

  async function refreshHabits() {
    var next = await fetchHabitsSafe();
    if (next === null) return;
    var sig = habitsSignatureOf(next);
    if (sig === habitsSignature) return;
    habitsData = next;
    habitsSignature = sig;
    renderHabits();
  }

  function shareText(text) {
    var payload = String(text || '').trim();
    if (!payload) return;
    if (window.PulseNative && typeof window.PulseNative.shareText === 'function') {
      window.PulseNative.shareText(payload);
      showToast('공유할 앱을 선택하세요.');
      return;
    }
    if (navigator.share) {
      navigator.share({ text: payload }).catch(function () {});
      return;
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(payload).then(function () {
        showToast('공유 기능이 없어 답장 초안을 복사했습니다.');
      }).catch(function () {});
    }
  }

  function updateOrbBadge(count) {
    unreadOrbCount = Math.max(0, count || 0);
    var badge = document.getElementById('orb-unread-badge');
    if (!badge) return;
    if (unreadOrbCount > 0) {
      badge.textContent = unreadOrbCount > 99 ? '99+' : String(unreadOrbCount);
      badge.classList.remove('hidden');
    } else {
      badge.classList.add('hidden');
    }
  }

  function isChatOpen() {
    var bd = document.getElementById('chat-sheet-backdrop');
    return !!(bd && !bd.classList.contains('hidden'));
  }

  function applyStateSnapshot(nextState, reason) {
    if (!nextState) return;
    var previousLatest = getLatestDecision();
    var previousId = previousLatest ? previousLatest.id : '';
    var prevAssistCount = ((state && state.chat_messages) || []).filter(function (m) { return m.role === 'assistant'; }).length;
    var prevSchedSig = scheduleSignature((state && state.schedule_blocks) || []);
    var nextSchedSig = scheduleSignature((nextState && nextState.schedule_blocks) || []);
    state = nextState;
    TODAY = (state.today || TODAY);
    var latest = getLatestDecision();
    var latestId = latest ? latest.id : '';
    var nextAssistCount = ((state && state.chat_messages) || []).filter(function (m) { return m.role === 'assistant'; }).length;
    var delta = Math.max(0, nextAssistCount - prevAssistCount);

    var pendingToast = '';
    if (latestId && latestId !== previousId && latest) {
      var pcRes = document.getElementById('pc-test-result');
      if (pcRes) {
        pcRes.textContent =
          '[' + latest.decision_type + '] ' + (latest.reason || '') +
          (latest.diff_summary ? '\n' + latest.diff_summary : '');
      }
      if (latest.decision_type === 'ACTION_PROPOSED' || latest.decision_type === 'HOLD') {
        timelineMode = 'diff';
        if (!isChatOpen()) {
          updateOrbBadge(unreadOrbCount + Math.max(1, delta));
        }
        pendingToast = '하루에게 새 메시지가 도착했어요.';
      } else if (delta === 0 && prevSchedSig === nextSchedSig) {
        return;
      }
    } else if (delta > 0 && !isChatOpen()) {
      updateOrbBadge(unreadOrbCount + delta);
    } else if (delta === 0 && prevSchedSig === nextSchedSig && (reason === 'poll' || reason === 'bg_tick' || reason === 'ingest')) {
      return;
    }
    renderAll();
    var locLabelEl = document.getElementById('settings-location-label');
    if (locLabelEl && state && state.user_location) {
      locLabelEl.textContent = state.user_location.label || '위치 갱신 완료';
    }
    if (pendingToast) showToast(pendingToast);
    if (reason === 'location' || reason === 'schedule_created' || reason === 'schedule_updated' || reason === 'schedule_deleted') {
      loadCurrentRoute(true);
    }
  }

  function getLatestPendingDecision() {
    var list = (state && state.decisions) || [];
    for (var i = 0; i < list.length; i++) {
      if (list[i].approval_status === 'PENDING' && list[i].decision_type === 'ACTION_PROPOSED') {
        return list[i];
      }
    }
    return null;
  }

  function getLatestDecision() {
    var list = (state && state.decisions) || [];
    return list.length ? list[0] : null;
  }

  function syncOrbFromState() {
    if (!window.PulseOrb) return;
    var pending = getLatestPendingDecision();
    if (pending) {
      window.PulseOrb.setOrbState('ACTION_PROPOSED', '변경 제안 대기');
      return;
    }
    var latest = getLatestDecision();
    if (latest) {
      if (latest.approval_status === 'APPROVED') {
        window.PulseOrb.setOrbState('APPROVED', '반영 완료');
        return;
      }
      if (latest.approval_status === 'REJECTED') {
        window.PulseOrb.setOrbState('REJECTED', '기존 유지');
        return;
      }
      window.PulseOrb.setOrbState(latest.decision_type || 'IDLE');
      return;
    }
    window.PulseOrb.setOrbState('IDLE');
  }

  function _toDateObj(val, fallbackDate) {
    var s = String(val || '').trim();
    if (!s) return null;
    if (/^\d{1,2}:\d{2}/.test(s)) {
      var dPart = fallbackDate || selectedDate || TODAY;
      return new Date(dPart + 'T' + s.slice(0, 5) + ':00');
    }
    return new Date(s);
  }

  function minutesBetween(startIso, endIso, fallbackDate) {
    var s = _toDateObj(startIso, fallbackDate);
    var e = _toDateObj(endIso, fallbackDate);
    if (!s || !e || isNaN(s.getTime()) || isNaN(e.getTime())) return '';
    var diff = Math.round((e - s) / 60000);
    return diff > 0 ? diff + '분' : '';
  }

  function hhmm(iso) {
    var s = String(iso || '').trim();
    if (/^\d{1,2}:\d{2}/.test(s)) return s.slice(0, 5).padStart(5, '0');
    if (s.length >= 16 && s.indexOf('T') !== -1) return s.slice(11, 16);
    var m = s.match(/(\d{2}:\d{2})/);
    return m ? m[1] : '';
  }

  function scheduleSignature(blocks) {
    return (blocks || []).map(function (b) {
      return [b.id, b.date, b.start_time, b.end_time, b.title, b.location_name, b.status, b.flexibility].join(':');
    }).join(',');
  }

  function isoToMinutes(val, fallbackDate) {
    var d = _toDateObj(val, fallbackDate);
    if (!d || isNaN(d.getTime())) return null;
    return d.getHours() * 60 + d.getMinutes();
  }

  function getScheduleDateMap(blocks) {
    var map = {};
    (blocks || []).forEach(function (b) {
      if (!b || !b.date) return;
      if (!map[b.date]) map[b.date] = [];
      map[b.date].push(b);
    });
    return map;
  }

  function statusMeta(status) {
    if (status === 'DELAYED') return { cls: 'delayed', label: '지연' };
    if (status === 'TENTATIVE') return { cls: 'tentative', label: '조정 중' };
    if (status === 'COMPLETED') return { cls: 'completed', label: '완료' };
    if (status === 'CANCELED') return { cls: 'canceled', label: '취소' };
    return null;
  }

  function playTimelineCommit(kind) {
    var tl = document.getElementById('timeline-container');
    if (!tl) return;
    tl.classList.remove('is-celebrating', 'is-settling');
    void tl.offsetWidth;
    tl.classList.add(kind === 'reject' ? 'is-settling' : 'is-celebrating');
    setTimeout(function () {
      tl.classList.remove('is-celebrating', 'is-settling');
    }, 900);
  }

  function travelPlanSig(plan) {
    if (!plan || !Array.isArray(plan.legs)) return '';
    return [plan.mode || '', plan.source || '', plan.start_at || '', plan.end_at || '',
      plan.summary || '', plan.total_minutes || '', plan.is_tight ? '1' : '0',
      plan.boarding_stop || '', plan.alighting_stop || '',
      plan.bus_summary || '', plan.bus_primary_line || '',
      plan.bus_alternative ? [plan.bus_alternative.start_at || '', plan.bus_alternative.end_at || '',
        plan.bus_alternative.summary || '', plan.bus_alternative.boarding_stop || '',
        plan.bus_alternative.alighting_stop || ''].join('.') : '',
      plan.legs.map(function (leg) {
        return [leg.type || '', leg.line || '', leg.minutes || 0, leg.start_at || '', leg.end_at || '',
          leg.boarding_stop || '', leg.boarding_code || '', leg.alighting_stop || '', leg.alighting_code || ''].join('.');
      }).join(',')].join('|');
  }

  function legIconSvg(type) {
    if (type === 'bus') {
      return '<svg viewBox="0 0 24 24"><rect x="4" y="3.5" width="16" height="15" rx="3.2"/><path d="M4 10.5h16M8 18.5v2M16 18.5v2M7.5 6.8h9"/><circle cx="8" cy="14.8" r="1"/><circle cx="16" cy="14.8" r="1"/></svg>';
    }
    if (type === 'taxi') {
      return '<svg viewBox="0 0 24 24"><path d="M4 15.5l1.6-5.2A2.5 2.5 0 0 1 8 8.6h8a2.5 2.5 0 0 1 2.4 1.7l1.6 5.2v3.2h-2.2v-1.4H6.2v1.4H4Z"/><path d="M9 8.6l.7-2.2h4.6l.7 2.2M7.5 15.4h.01M16.5 15.4h.01"/></svg>';
    }
    if (type === 'wait') {
      return '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 1.8"/></svg>';
    }
    return '<svg viewBox="0 0 24 24"><circle cx="13" cy="4.8" r="1.8"/><path d="M10.5 20l1.6-5.4-2.4-2 1.2-4.4 2.8 2 2.6.8"/><path d="M7.5 13l2-3.4M15.2 15.2L17.5 20"/></svg>';
  }

  function travelPlanLegLabel(leg) {
    var type = leg.type || 'walk';
    var mins = Number(leg.minutes || 0);
    if (type === 'bus') return (leg.line || leg.label || '버스') + ' ' + mins + '분';
    if (type === 'taxi') return '택시 ' + mins + '분';
    if (type === 'wait') return '대기 ' + mins + '분';
    return '도보 ' + mins + '분';
  }

  function renderJourneyStripHtml(plan) {
    if (!plan || !Array.isArray(plan.legs) || !plan.legs.length) return '';
    var legs = plan.legs.filter(function (leg) { return leg.type !== 'wait'; }).slice(0, 4);
    if (!legs.length) legs = plan.legs.slice(0, 4);
    var chips = '';
    legs.forEach(function (leg, idx) {
      var type = leg.type || 'walk';
      chips +=
        '<span class="journey-leg is-' + esc(type) + '" style="--j:' + idx + '">' +
          '<span class="journey-leg-icon">' + legIconSvg(type) + '</span>' +
          '<span class="journey-leg-text">' + esc(travelPlanLegLabel(leg)) + '</span>' +
        '</span>';
      if (idx < legs.length - 1) {
        chips += '<span class="journey-link" aria-hidden="true"><i></i></span>';
      }
    });
    var altHtml = '';
    if (plan.mode !== 'TRANSIT' && plan.bus_summary && Number(plan.bus_total_minutes) > 0) {
      altHtml = '<span class="journey-alt" title="' + esc(plan.bus_summary) + '">버스 ' + esc(String(plan.bus_total_minutes)) + '분</span>';
    }
    return '<div class="planner-journey' + (plan.is_tight ? ' is-tight' : '') + '" data-mode="' + esc(plan.mode || 'TRANSIT') + '">' + chips + altHtml + '</div>';
  }

  function renderBusTicketHtml(plan) {
    if (!plan || !Array.isArray(plan.legs)) return '';
    var busLegs = plan.legs.filter(function (leg) { return leg.type === 'bus'; });
    if (!busLegs.length) return '';
    var isNaver = plan.source === 'naver_transit';
    var sourceLabel = isNaver ? 'NAVER MAP' : 'AUTO ROUTE';
    var walkLegs = plan.legs.filter(function (leg) { return leg.type === 'walk'; });
    var waitLegs = plan.legs.filter(function (leg) { return leg.type === 'wait'; });
    var waitTotal = waitLegs.reduce(function (sum, leg) { return sum + Number(leg.minutes || 0); }, 0);
    var legsHtml = busLegs.map(function (leg, idx) {
      var line = leg.line || '버스';
      var vehicle = leg.vehicle === 'subway' ? '지하철' : '버스';
      var board = leg.boarding_stop || leg.from || '';
      var alight = leg.alighting_stop || leg.to || '';
      var boardCode = leg.boarding_code || '';
      var alightCode = leg.alighting_code || '';
      var lineColor = leg.route_color || '#1F4BFF';
      return (
        '<div class="bus-ticket-leg" style="--line-color:' + esc(lineColor) + ';--j:' + idx + '">' +
          '<div class="bus-ticket-leg-head">' +
            '<span class="bus-ticket-line">' + esc(line) + '</span>' +
            '<span class="bus-ticket-leg-meta">' + esc(vehicle) + ' · ' + esc(String(leg.stop_count || 0)) + '정거장 · ' + esc(String(leg.minutes || 0)) + '분</span>' +
            (leg.realtime ? '<span class="bus-ticket-live">실시간</span>' : '') +
          '</div>' +
          '<div class="bus-ticket-stop-row">' +
            '<span class="bus-ticket-badge is-board">승차</span>' +
            '<span class="bus-ticket-time">' + esc(hhmm(leg.start_at)) + '</span>' +
            '<span class="bus-ticket-stop">' + esc(board) + '</span>' +
            (boardCode ? '<span class="bus-ticket-code">' + esc(boardCode) + '</span>' : '') +
          '</div>' +
          '<div class="bus-ticket-stop-row">' +
            '<span class="bus-ticket-badge is-alight">하차</span>' +
            '<span class="bus-ticket-time">' + esc(hhmm(leg.end_at)) + '</span>' +
            '<span class="bus-ticket-stop">' + esc(alight) + '</span>' +
            (alightCode ? '<span class="bus-ticket-code">' + esc(alightCode) + '</span>' : '') +
          '</div>' +
        '</div>'
      );
    }).join('');
    var footBits = [];
    if (walkLegs.length) footBits.push('도보 ' + Number(walkLegs[0].minutes || 0) + '분 → 승차');
    if (waitTotal > 0) footBits.push('대기 ' + waitTotal + '분');
    if (walkLegs.length > 1) footBits.push('하차 후 도보 ' + Number(walkLegs[walkLegs.length - 1].minutes || 0) + '분');
    var linkHtml = '';
    if (isNaver && (plan.naver_web_url || plan.naver_deep_link)) {
      linkHtml = '<a class="bus-ticket-link" href="' + esc(plan.naver_web_url || '#') + '" target="_blank" rel="noopener" data-naver-link="' + esc(plan.naver_deep_link || '') + '">네이버 지도에서 보기 ↗</a>';
    }
    return (
      '<div class="bus-ticket">' +
        '<div class="bus-ticket-head">' +
          '<span class="bus-ticket-title">버스 탑승 정보</span>' +
          '<span class="bus-ticket-total">총 ' + esc(String(plan.total_minutes || 0)) + '분</span>' +
        '</div>' +
        legsHtml +
        (footBits.length || linkHtml
          ? '<div class="bus-ticket-foot"><span>' + esc(footBits.join(' · ')) + '</span>' + linkHtml + '</div>'
          : '') +
      '</div>'
    );
  }

  function renderTransitGuidanceHtml(guidance) {
    if (!guidance) return '';
    var status = String(guidance.status || 'GO_NOW');
    var statusTitle = {
      GO_NOW: '지금 출발할 시간이에요',
      TIGHT: '서둘러 출발해야 해요',
      AT_STOP: '정류장에 도착했어요',
      ON_BUS: '버스 탑승 중'
    }[status] || '지금 이동할 시간이에요';
    var line = guidance.line || '버스';
    var board = guidance.boarding_stop || '';
    var alight = guidance.alighting_stop || '';
    var boardCode = guidance.boarding_code || '';
    var alightCode = guidance.alighting_code || '';
    var loc = guidance.current_location || '현재 위치';
    var routeText = board + (boardCode ? ' (' + boardCode + ')' : '') +
      ' 승차 → ' + alight + (alightCode ? ' (' + alightCode + ')' : '') + ' 하차';
    var countText = '';
    if (status === 'ON_BUS') {
      countText = (guidance.alighting_time || '') + ' 하차';
    } else if (status === 'AT_STOP') {
      countText = '지금 탑승';
    } else {
      countText = guidance.boarding_time ? (guidance.boarding_time + ' 승차') : '';
    }
    var footText = '';
    if (status === 'ON_BUS') {
      footText = '현재 위치 ' + loc + ' · ' + alight + '에서 내려 ' + (guidance.destination || '목적지') + '까지 이동하세요';
    } else if (guidance.is_at_stop) {
      footText = loc === board
        ? ('현재 위치 ' + loc + ' · 정류장 근처')
        : ('현재 위치 ' + loc + ' · ' + board + ' 정류장 근처');
    } else if (guidance.walk_minutes !== null && guidance.walk_minutes !== undefined) {
      footText = '현재 위치 ' + loc + ' · ' + board + '까지 도보 약 ' + guidance.walk_minutes + '분';
    } else {
      footText = '현재 위치 ' + loc + ' · 위치 권한을 허용하면 도보 시간을 계산해요';
    }
    return (
      '<div class="transit-live-banner is-' + esc(status.toLowerCase()) + '" data-guidance-travel="' + esc(guidance.travel_id || '') + '">' +
        '<div class="transit-live-head">' +
          '<span class="transit-live-pulse" aria-hidden="true"></span>' +
          '<span class="transit-live-eyebrow">LIVE · 위치 기반 탑승 안내</span>' +
          '<span class="transit-live-status">' + esc(statusTitle) + '</span>' +
        '</div>' +
        '<div class="transit-live-main">' +
          '<span class="transit-live-line">' + esc(line) + '</span>' +
          '<div class="transit-live-copy">' +
            '<div class="transit-live-title">' + esc(guidance.boarding_time || '') + ' ' + esc(line) + ' 버스 · ' + esc(board) + ' 승차</div>' +
            '<div class="transit-live-route">' + esc(routeText) + '</div>' +
          '</div>' +
          '<span class="transit-live-count">' + esc(countText) + '</span>' +
        '</div>' +
        '<div class="transit-live-foot">' + esc(footText) + '</div>' +
      '</div>'
    );
  }

  function bindGuidanceBanner(root) {
    if (!root) return;
    root.querySelectorAll('[data-guidance-travel]').forEach(function (el) {
      el.addEventListener('click', function () {
        var travelId = el.getAttribute('data-guidance-travel');
        if (!travelId || !state || !Array.isArray(state.schedule_blocks)) return;
        var blk = null;
        for (var i = 0; i < state.schedule_blocks.length; i++) {
          if (state.schedule_blocks[i].id === travelId) { blk = state.schedule_blocks[i]; break; }
        }
        if (blk) openFloatingApptCard(blk, el);
      });
    });
    root.querySelectorAll('[data-naver-link]').forEach(function (link) {
      link.addEventListener('click', function (ev) {
        ev.stopPropagation();
        var deepLink = link.getAttribute('data-naver-link') || '';
        if (deepLink && window.PulseNative && typeof window.PulseNative.openExternalUrl === 'function') {
          ev.preventDefault();
          window.PulseNative.openExternalUrl(deepLink);
        }
      });
    });
  }

  function buildTravelPlanDetailHtml(plan, compact) {
    if (!plan || !Array.isArray(plan.legs) || !plan.legs.length) return '';
    var primaryLine = plan.primary_line || plan.bus_primary_line || '';
    var transitLeg = (plan.legs || []).find(function (leg) { return leg.type === 'bus'; }) || {};
    var transitVehicle = transitLeg.vehicle === 'subway' ? '지하철' : '버스';
    var title = plan.mode === 'TAXI'
      ? '택시 이동'
      : plan.mode === 'WALK'
        ? '도보 이동'
        : (primaryLine ? primaryLine + ' ' + transitVehicle : '대중교통 이동');
    var badges = [];
    if (plan.total_minutes) badges.push('<span>총 ' + esc(String(plan.total_minutes)) + '분</span>');
    if (plan.is_tight) badges.push('<span class="is-tight">시간 촉박</span>');

    var eyebrowText = plan.source === 'naver_transit' ? 'NAVER MAP · 대중교통' : 'ROUTE';

    if (compact) {
      return (
        '<div class="travel-plan-detail is-compact">' +
          '<div class="travel-plan-detail-head">' +
            '<div>' +
              '<div class="travel-plan-eyebrow">' + eyebrowText + '</div>' +
              '<div class="travel-plan-detail-title">' + esc(title) + '</div>' +
            '</div>' +
            (badges.length ? '<div class="travel-plan-badges">' + badges.join('') + '</div>' : '') +
          '</div>' +
          renderJourneyStripHtml(plan) +
        '</div>'
      );
    }

    var stepsHtml = plan.legs.map(function (leg, idx) {
      var type = leg.type || 'walk';
      var timeText = hhmm(leg.start_at) + (leg.end_at ? ' – ' + hhmm(leg.end_at) : '');
      var stepTitle = '';
      var sub = '';
      if (type === 'bus') {
        var stopCount = Number(leg.stop_count || (typeof leg.stops === 'number' ? leg.stops : 0) || 0);
        var vehicleLabel = leg.vehicle === 'subway' ? '지하철' : '버스';
        stepTitle = (leg.line || vehicleLabel) + ' ' + vehicleLabel +
          (stopCount ? ' · ' + stopCount + '정거장' : '') +
          (leg.minutes ? ' · ' + leg.minutes + '분' : '');
        var board = leg.boarding_stop || leg.from || '';
        var alight = leg.alighting_stop || leg.to || '';
        var boardCode = leg.boarding_code ? ' (' + leg.boarding_code + ')' : '';
        var alightCode = leg.alighting_code ? ' (' + leg.alighting_code + ')' : '';
        if (board || alight) {
          sub = '승차 ' + board + boardCode + ' → 하차 ' + alight + alightCode;
        }
      } else if (type === 'taxi') {
        stepTitle = '택시 이동';
      } else if (type === 'wait') {
        stepTitle = leg.detail || '버스 승차 대기';
      } else {
        stepTitle = (leg.from || '') + ' → ' + (leg.to || '');
      }
      if (type !== 'bus') {
        sub = (leg.detail && leg.detail !== stepTitle) ? leg.detail : '';
      }
      if (type === 'wait' && !sub) sub = leg.from || '';
      var stopsHtml = '';
      if (type === 'bus' && Array.isArray(leg.stops) && leg.stops.length > 2) {
        var stopRows = leg.stops.map(function (stop) {
          var stopName = stop.name || stop.displayName || '';
          var stopCode = stop.code ? '<span class="travel-stop-code">' + esc(stop.code) + '</span>' : '';
          var stopTime = stop.departure_at || stop.arrival_at ? '<span class="travel-stop-time">' + esc(hhmm(stop.departure_at || stop.arrival_at)) + '</span>' : '';
          return '<div class="travel-stop-row"><span class="travel-stop-name">' + esc(stopName) + '</span>' + stopCode + stopTime + '</div>';
        }).join('');
        stopsHtml =
          '<details class="travel-stop-details">' +
            '<summary>정류장 ' + leg.stops.length + '개 보기</summary>' +
            '<div class="travel-stop-list">' + stopRows + '</div>' +
          '</details>';
      }
      return (
        '<div class="travel-step is-' + esc(type) + '" style="--j:' + idx + '">' +
          '<div class="travel-step-time">' + esc(timeText) + '</div>' +
          '<div class="travel-step-rail">' +
            (idx < plan.legs.length - 1 ? '<span class="travel-step-line" aria-hidden="true"></span>' : '') +
            '<span class="travel-step-node">' + legIconSvg(type) + '</span>' +
          '</div>' +
          '<div class="travel-step-body">' +
            '<div class="travel-step-title">' + esc(stepTitle) + '</div>' +
            (sub ? '<div class="travel-step-sub">' + esc(sub) + '</div>' : '') +
            stopsHtml +
          '</div>' +
        '</div>'
      );
    }).join('');

    var altParts = [];
    if (plan.mode === 'TAXI' && plan.bus_summary) {
      var altBus = plan.bus_alternative || {};
      var altStops = (altBus.boarding_stop && altBus.alighting_stop)
        ? ' · ' + altBus.boarding_stop + ' 승차 → ' + altBus.alighting_stop + ' 하차'
        : '';
      altParts.push('버스 대안 · ' + plan.bus_summary + altStops);
    } else if (plan.taxi_minutes) {
      altParts.push('택시 대안 · ' + plan.taxi_minutes + '분' + (plan.taxi_fare ? ' (약 ' + Number(plan.taxi_fare).toLocaleString() + '원)' : ''));
    }
    if (plan.boarding_stop && plan.alighting_stop && plan.mode === 'TRANSIT' && plan.source !== 'naver_transit') {
      altParts.push(plan.boarding_stop + ' 승차 → ' + plan.alighting_stop + ' 하차');
    }
    var naverLinkHtml = '';
    if (plan.source === 'naver_transit' && (plan.naver_web_url || plan.naver_deep_link)) {
      naverLinkHtml = '<a class="travel-plan-link" href="' + esc(plan.naver_web_url || '#') + '" target="_blank" rel="noopener" data-naver-link="' + esc(plan.naver_deep_link || '') + '">네이버 지도에서 전체 경로 보기 ↗</a>';
    }

    return (
      '<div class="travel-plan-detail' + (plan.is_tight ? ' is-tight' : '') + '">' +
        '<div class="travel-plan-detail-head">' +
          '<div>' +
            '<div class="travel-plan-eyebrow">' + eyebrowText + '</div>' +
            '<div class="travel-plan-detail-title">' + esc(title) + '</div>' +
          '</div>' +
          (badges.length ? '<div class="travel-plan-badges">' + badges.join('') + '</div>' : '') +
        '</div>' +
        '<div class="travel-plan-steps">' + stepsHtml + '</div>' +
        (altParts.length ? '<div class="travel-plan-alt">' + altParts.map(esc).join('<span class="travel-plan-alt-dot">·</span>') + '</div>' : '') +
        naverLinkHtml +
      '</div>'
    );
  }

  function getLinkedTravelPlan(block) {
    if (!block || !state || !Array.isArray(state.schedule_blocks)) return null;
    var blocks = state.schedule_blocks;
    var linked = null;
    for (var i = 0; i < blocks.length; i++) {
      if (blocks[i].id === 'blk_travel_' + block.id) { linked = blocks[i]; break; }
    }
    if (!linked) {
      for (var j = 0; j < blocks.length; j++) {
        var b = blocks[j];
        if (b.flexibility !== 'TRAVEL' || !b.travel_plan || !Array.isArray(b.travel_plan.legs)) continue;
        if (b.travel_plan.destination === block.location_name && String(b.end_time || '') <= String(block.start_time || '')) {
          linked = b;
        }
      }
    }
    return linked && linked.travel_plan && Array.isArray(linked.travel_plan.legs) && linked.travel_plan.legs.length
      ? linked.travel_plan
      : null;
  }

  function renderTimeline() {
    var container = document.getElementById('timeline-container');
    var noticeBar = document.getElementById('notice-bar');
    var noticeTitle = document.getElementById('notice-title');
    var noticeText = document.getElementById('notice-text');
    var dock = document.getElementById('approval-dock');
    var dockTitle = document.getElementById('dock-title');
    var dockDraft = document.getElementById('dock-draft-text');
    var dockDraftRow = document.getElementById('dock-draft-row');
    var countLabel = document.getElementById('section-count-label');
    if (!container || !state) return;

    var pending = getLatestPendingDecision();
    var currentBlocks = state.schedule_blocks || [];
    var showingDiff = !!(pending && timelineMode === 'diff' && Array.isArray(pending.after_blocks) && pending.after_blocks.length);

    document.querySelectorAll('[data-timeline-mode]').forEach(function (b) {
      b.classList.toggle('is-active', b.getAttribute('data-timeline-mode') === timelineMode);
    });

    var blocksToRender = currentBlocks;
    var beforeMap = {};
    var beforeIds = {};
    var afterIds = {};
    if (showingDiff) {
      (pending.before_blocks || []).forEach(function (b) {
        beforeMap[b.id] = b;
        beforeIds[b.id] = true;
      });
      blocksToRender = (pending.after_blocks || []).slice();
      blocksToRender.forEach(function (b) { afterIds[b.id] = true; });
      currentBlocks.forEach(function (b) {
        if (!beforeIds[b.id] && !afterIds[b.id]) blocksToRender.push(b);
      });
    }

    var filtered = blocksToRender.filter(function (b) {
      return !b.date || b.date === selectedDate;
    }).slice().sort(function (a, b) {
      return String(a.start_time || '').localeCompare(String(b.start_time || ''));
    });
    var adherenceMap = getAdherenceMap();

    if (countLabel) countLabel.textContent = filtered.length + '건';
    var activeGuidance = (!showingDiff && selectedDate === TODAY &&
      state && state.transit_guidance) ? state.transit_guidance : null;

    // 변경안은 타임라인 위 배너가 아니라 대화 메시지로 안내하므로 상단 notice-bar는 항상 숨깁니다.
    if (noticeBar) noticeBar.classList.add('hidden');
    if (dock) dock.classList.add('hidden');
    var rejRowReset = document.getElementById('dock-reject-row');
    if (rejRowReset) {
      rejRowReset.classList.remove('is-open');
      rejRowReset.setAttribute('aria-hidden', 'true');
    }
    container.classList.toggle('is-diff-mode', showingDiff);
    container.classList.toggle('is-current-mode', !showingDiff);

    var guidanceSig = activeGuidance ? [
      activeGuidance.status || '', activeGuidance.travel_id || '', activeGuidance.boarding_at || '',
      activeGuidance.current_location || '', activeGuidance.walk_minutes, activeGuidance.is_at_stop ? '1' : '0',
      activeGuidance.is_tight ? '1' : '0', activeGuidance.line || '',
      activeGuidance.boarding_stop || '', activeGuidance.alighting_stop || ''
    ].join('.') : '';
    var adherenceSig = filtered.map(function (b) {
      var a = adherenceMap[b.id];
      return a ? [b.id, a.status || '', a.delay_minutes || 0, a.message || ''].join(':') : '';
    }).join(';');
    var tlSig = selectedDate + '|' + timelineMode + '|' + (pending ? pending.id : '') + '|g:' + guidanceSig + '|a:' + adherenceSig + '|' +
      filtered.map(function (b) {
        var prev = beforeMap[b.id] || {};
        return [b.id, b.title, b.start_time, b.end_time, b.location_name, b.status, b.flexibility, prev.start_time || '', prev.location_name || '', travelPlanSig(b.travel_plan)].join(':');
      }).join(';');
    if (tlSig === lastTimelineSig && container.children.length > 0) {
      return;
    }
    lastTimelineSig = tlSig;
    lastTimelineDate = selectedDate;

    if (!filtered.length) {
      var emptyGuidanceHtml = activeGuidance ? renderTransitGuidanceHtml(activeGuidance) : '';
      var backTodayHtml = isToday(selectedDate) ? '' :
        '<div class="empty-cta-row"><button type="button" class="day-empty-cta" id="btn-back-today">오늘 일정 보기</button></div>';
      container.innerHTML = emptyGuidanceHtml +
        '<div class="timeline-empty">' +
          '<div class="timeline-empty-art" aria-hidden="true"><span></span><span></span><span></span></div>' +
          '<div class="timeline-empty-title">' + (isToday(selectedDate) ? '오늘은 아직 일정이 없어요' : esc(selectedDate.slice(5).replace('-', '.')) + '은 아직 일정이 없어요') + '</div>' +
          '<div class="empty-orb-hint">구슬을 위로 당겨 하루에게 말해 일정을 추가해보세요.</div>' +
          backTodayHtml +
        '</div>';
      var backBtn = document.getElementById('btn-back-today');
      if (backBtn) {
        backBtn.addEventListener('click', function () {
          selectDay(TODAY);
        });
      }
      bindGuidanceBanner(container);
      syncTimelineFade();
      return;
    }

    var html = activeGuidance ? renderTransitGuidanceHtml(activeGuidance) : '';
    for (var i = 0; i < filtered.length; i++) {
      var blk = filtered[i];
      var isTravel = blk.flexibility === 'TRAVEL';
      var isSoft = blk.flexibility === 'SOFT';
      var tPlan = (isTravel && blk.travel_plan && Array.isArray(blk.travel_plan.legs) && blk.travel_plan.legs.length)
        ? blk.travel_plan : null;
      var prevBlk = beforeMap[blk.id];
      var isNew = showingDiff && !!afterIds[blk.id] && !prevBlk;
      var isTimeChanged = !!(prevBlk && prevBlk.start_time !== blk.start_time);
      var isLocChanged = !!(prevBlk && prevBlk.location_name !== blk.location_name);
      var isShifted = isTimeChanged || isLocChanged;
      var startMin = isoToMinutes(blk.start_time, blk.date);
      var endMin = isoToMinutes(blk.end_time, blk.date);
      var durMin = (startMin != null && endMin != null && endMin > startMin) ? endMin - startMin : 0;

      if (i > 0) {
        var prevShown = filtered[i - 1];
        var prevEndMin = isoToMinutes(prevShown.end_time, prevShown.date);
        if (prevEndMin != null && startMin != null) {
          var gap = startMin - prevEndMin;
          if (gap < 0) {
            html += '<div class="timeline-gap is-overlap" style="--i:' + i + '"><span class="timeline-gap-label">겹침 ' + Math.abs(gap) + '분</span></div>';
          }
        }
      }

      var tone = isShifted ? 'shifted' : isTravel ? 'travel' : isSoft ? 'soft' : 'hard';
      var iconSvg = {
        hard: '<svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="16" rx="3"/><path d="M8 3v4M16 3v4M3 11h18"/></svg>',
        soft: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 1.8"/></svg>',
        travel: '<svg viewBox="0 0 24 24"><path d="M4 12h15"/><path d="M13 6l6 6-6 6"/></svg>',
        shifted: '<svg viewBox="0 0 24 24"><path d="M4 7h4l8 10h4"/><path d="M17 3.5L21 7l-4 3.5"/><path d="M4 17h4l3-3.6"/></svg>'
      }[tone];

      var tagHtml = '';
      if (showingDiff) {
        var tagLabel = isNew ? (isTravel ? '신규 이동' : '신규')
          : (isTimeChanged && isLocChanged) ? '시간·장소 변경'
          : isTimeChanged ? '재배치'
          : isLocChanged ? '장소 변경'
          : '';
        if (tagLabel) tagHtml = '<span class="planner-tag is-' + tone + '">' + tagLabel + '</span>';
      }
      var stMeta = statusMeta(blk.status);
      var statusHtml = stMeta ? '<span class="planner-status is-' + stMeta.cls + '">' + stMeta.label + '</span>' : '';
      var adhHtml = '';
      var adh = isTravel ? null : adherenceMap[blk.id];
      if (adh) {
        var adhDelay = Number(adh.delay_minutes) || 0;
        var adhLabel = '';
        var adhCls = '';
        if (adh.status === 'AT_RISK') {
          adhLabel = '지각 위험' + (adhDelay > 0 ? ' · ' + adhDelay + '분' : '');
          adhCls = 'is-risk';
        } else if (adh.status === 'LATE') {
          adhLabel = adhDelay > 0 ? ('지각 중 · ' + adhDelay + '분') : '지금 출발';
          adhCls = 'is-late';
        } else if (adh.status === 'MISSED') {
          adhLabel = '미참석 확인 필요';
          adhCls = 'is-missed';
        }
        if (adhLabel) {
          adhHtml = '<span class="adherence-pill ' + adhCls + '" title="' + esc(adh.message || adhLabel) + '">' + esc(adhLabel) + '</span>';
        }
      }
      var metaHtml = (tagHtml || statusHtml || adhHtml) ? '<div class="planner-title-meta">' + tagHtml + statusHtml + adhHtml + '</div>' : '';

      var deltaMin = 0;
      if (isTimeChanged) {
        var oldStartMin = isoToMinutes(prevBlk.start_time, prevBlk.date);
        if (oldStartMin != null && startMin != null) deltaMin = startMin - oldStartMin;
      }
      var deltaHtml = isTimeChanged ? '<span class="planner-pill-cta is-shifted">' + (deltaMin > 0 ? '+' : '') + deltaMin + '분</span>' : '';

      var displayTitle = blk.title;
      var locHtml = '';
      if (isTravel) {
        var routeMatch = String(blk.title || '').match(/^이동\s*:\s*(.+)$/);
        if (routeMatch) {
          displayTitle = '이동';
          locHtml = esc(routeMatch[1]);
        } else {
          displayTitle = blk.title || '이동';
          locHtml = blk.location_name && blk.location_name !== displayTitle ? esc(blk.location_name) : '';
        }
      } else {
        locHtml = esc(blk.location_name);
        if (isLocChanged && prevBlk.location_name) {
          locHtml += '<span class="planner-old-loc">' + esc(prevBlk.location_name) + '</span>';
        }
      }

      var transitQuickHtml = '';
      var busTicketHtml = tPlan ? renderBusTicketHtml(tPlan) : '';
      var journeyHtml = tPlan ? (busTicketHtml ? '' : renderJourneyStripHtml(tPlan)) : '';
      if (isTravel) {
        var durNum = durMin || parseInt(String(minutesBetween(blk.start_time, blk.end_time, blk.date)).replace(/\D/g, ''), 10) || 18;
        var isAlreadyTaxi = (blk.title || '').indexOf('택시') !== -1;
        var busMins = isAlreadyTaxi ? Math.max(8, Math.round(durNum * 1.5)) : durNum;
        var taxiMins = isAlreadyTaxi ? durNum : Math.max(5, Math.round(durNum * 0.58));
        var busShortLabel = busMins + '분';
        if (tPlan) {
          var planTaxi = Number(tPlan.taxi_minutes) || 0;
          if (planTaxi > 0) taxiMins = planTaxi;
          if (tPlan.mode === 'TRANSIT') {
            busMins = Number(tPlan.total_minutes) || busMins;
            busShortLabel = tPlan.primary_line ? esc(tPlan.primary_line) : busMins + '분';
          } else if (tPlan.bus_total_minutes) {
            busMins = Number(tPlan.bus_total_minutes) || busMins;
            busShortLabel = tPlan.bus_primary_line ? esc(tPlan.bus_primary_line) : busMins + '분';
          }
        }
        var destQuery = encodeURIComponent(blk.location_name || blk.title || '목적지');
        var prevNonTravel = null;
        for (var pIdx = i - 1; pIdx >= 0; pIdx--) {
          if (filtered[pIdx] && filtered[pIdx].flexibility !== 'TRAVEL') {
            prevNonTravel = filtered[pIdx];
            break;
          }
        }
        var origLabel = (tPlan && tPlan.origin) || (prevNonTravel && prevNonTravel.location_name) || ((state && state.user_location && state.user_location.label) || '현재 위치');
        var busDestLabel = (tPlan && tPlan.destination) || blk.location_name || '';
        transitQuickHtml =
          '<div class="planner-transit-actions">' +
            '<button type="button" class="planner-transit-btn" data-transit-origin="' + esc(origLabel) + '" data-transit-bus="' + esc(busDestLabel) + '" data-transit-plan-id="' + esc(blk.id) + '" aria-label="버스 정보 보기" title="버스 ' + busMins + '분">버스</button>' +
            '<button type="button" class="planner-transit-btn is-taxi" data-transit-taxi="' + destQuery + '" data-taxi-mins="' + taxiMins + '" aria-label="택시 호출" title="택시 ' + taxiMins + '분">택시</button>' +
          '</div>';
      }

      var manageHtml = '';
      if (!isTravel && !showingDiff) {
        manageHtml =
          '<button type="button" class="planner-check-btn' + (blk.status === 'COMPLETED' ? ' is-done' : '') + '" data-toggle-complete="' + esc(blk.id) + '" aria-label="완료 체크">' + (blk.status === 'COMPLETED' ? '완료됨' : '완료') + '</button>' +
          '<button type="button" class="planner-mini-icon-btn" data-edit-block="' + esc(blk.id) + '" aria-label="일정 수정"><svg viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg></button>';
      }
      var actionsHtml =
        '<div class="planner-card-actions">' +
          deltaHtml +
          (isTravel ? transitQuickHtml : manageHtml) +
        '</div>';

      var cardCls = 'planner-card';
      if (isTravel) cardCls += ' is-transit';
      else if (isShifted) cardCls += ' is-shifted';
      if (isNew) cardCls += ' is-new';
      if (tPlan) cardCls += ' has-journey';
      if (tPlan && tPlan.is_tight) cardCls += ' is-tight-route';
      if (blk.status === 'COMPLETED') cardCls += ' is-completed';
      if (expandedBlockId === blk.id) cardCls += ' is-expanded';

      html +=
        '<div class="' + cardCls + '" style="--i:' + i + '" data-block-id="' + esc(blk.id) + '" data-loc="' + esc(blk.location_name) + '">' +
          '<div class="planner-time-col">' +
            '<span class="planner-time-main">' + hhmm(blk.start_time) + '</span>' +
            '<span class="planner-time-arrow" aria-hidden="true">↓</span>' +
            '<span class="planner-time-end">' + hhmm(blk.end_time) + '</span>' +
            (isTimeChanged ? '<span class="planner-time-old">' + hhmm(prevBlk.start_time) + '</span>' : '') +
          '</div>' +
          '<span class="planner-dot" aria-hidden="true"></span>' +
          '<div class="planner-card-body">' +
            '<div class="planner-card-top">' +
              '<span class="planner-icon is-' + tone + '">' + iconSvg + '</span>' +
              '<div class="planner-text">' +
                '<div class="planner-title-row">' +
                  '<span class="planner-title' + (isTimeChanged ? ' is-shifted' : '') + '">' + esc(displayTitle) + '</span>' +
                  metaHtml +
                '</div>' +
                (locHtml ? '<div class="planner-loc">' + locHtml + '</div>' : '') +
              '</div>' +
            '</div>' +
            journeyHtml +
            busTicketHtml +
            '<div class="planner-card-bot">' +
              '<span class="planner-dur-text">' + (durMin ? durMin + '분' : '시간 미정') + '</span>' +
              actionsHtml +
            '</div>' +
          '</div>' +
        '</div>';
    }
    container.innerHTML = html;
    bindGuidanceBanner(container);

    container.querySelectorAll('[data-transit-bus]').forEach(function (busBtn) {
      busBtn.addEventListener('click', function (e) {
        e.stopPropagation();
        var dest = busBtn.getAttribute('data-transit-bus') || '목적지';
        var orig = busBtn.getAttribute('data-transit-origin') || ((state && state.user_location && state.user_location.label) || '현재 위치');
        var planId = busBtn.getAttribute('data-transit-plan-id') || '';
        var plan = null;
        if (planId) {
          for (var fi = 0; fi < filtered.length; fi++) {
            if (filtered[fi].id === planId && filtered[fi].travel_plan) { plan = filtered[fi].travel_plan; break; }
          }
          if (!plan && state && Array.isArray(state.schedule_blocks)) {
            for (var sj = 0; sj < state.schedule_blocks.length; sj++) {
              if (state.schedule_blocks[sj].id === planId && state.schedule_blocks[sj].travel_plan) {
                plan = state.schedule_blocks[sj].travel_plan; break;
              }
            }
          }
        }
        var modalPlan = (plan && plan.bus_alternative) ? plan.bus_alternative : plan;
        openTransitBusModal(orig, dest, modalPlan);
      });
    });

    container.querySelectorAll('[data-transit-taxi]').forEach(function (taxiBtn) {
      taxiBtn.addEventListener('click', function (e) {
        e.stopPropagation();
        var destEnc = taxiBtn.getAttribute('data-transit-taxi') || '';
        var mins = taxiBtn.getAttribute('data-taxi-mins') || '10';
        var deepLink = 'kakaot://taxi?dest_name=' + destEnc;
        showToast('택시 호출 연결 중... (예상 약 ' + mins + '분)');
        if (window.PulseNative && typeof window.PulseNative.openExternalUrl === 'function') {
          window.PulseNative.openExternalUrl(deepLink);
        } else {
          window.open('https://t.kakao.com', '_blank', 'noopener');
        }
      });
    });

    container.querySelectorAll('[data-toggle-complete]').forEach(function (chkBtn) {
      chkBtn.addEventListener('click', async function (e) {
        e.stopPropagation();
        var bid = chkBtn.getAttribute('data-toggle-complete');
        try {
          var res = await apiPost('/api/schedule/' + encodeURIComponent(bid) + '/toggle_complete', {});
          state = res.state;
          renderAll();
        } catch (err) {
          showToast('상태 변경 실패: ' + err.message);
        }
      });
    });

    container.querySelectorAll('[data-edit-block]').forEach(function (editBtn) {
      editBtn.addEventListener('click', function (e) {
        e.stopPropagation();
        var bid = editBtn.getAttribute('data-edit-block');
        var target = null;
        for (var k = 0; k < filtered.length; k++) {
          if (filtered[k].id === bid) { target = filtered[k]; break; }
        }
        if (target) openScheduleEditor(target, target.date || selectedDate);
      });
    });

    container.querySelectorAll('.planner-card').forEach(function (card) {
      card.addEventListener('click', function () {
        var bid = card.getAttribute('data-block-id');
        var blk = null;
        for (var k = 0; k < filtered.length; k++) {
          if (filtered[k].id === bid) { blk = filtered[k]; break; }
        }
        if (blk) {
          var bodyEl = card.querySelector('.planner-card-body') || card;
          openFloatingApptCard(blk, bodyEl);
        }
      });
    });

    syncTimelineFade();
  }

  async function openTransitBusModal(originLabel, destLabel, plan) {
    var existing = document.getElementById('transit-bus-modal');
    if (existing) existing.remove();

    var modal = document.createElement('div');
    modal.id = 'transit-bus-modal';
    modal.className = 'transit-bus-backdrop';
    modal.innerHTML =
      '<div class="transit-bus-card">' +
        '<div class="transit-bus-head">' +
          '<div>' +
            '<div class="transit-bus-eyebrow">실시간 버스 안내</div>' +
            '<div class="transit-bus-title">' + esc(destLabel || '목적지') + ' 방면</div>' +
          '</div>' +
          '<button type="button" class="schedule-diff-close" id="btn-close-bus-modal">닫기</button>' +
        '</div>' +
        '<div class="transit-bus-body" id="transit-bus-body">' +
          '<div class="transit-bus-loading">정류장 위치와 도착 예정 시간을 불러오는 중...</div>' +
        '</div>' +
        '<div class="transit-bus-footer">' +
          '<button type="button" class="schedule-diff-btn is-cancel" id="btn-bus-modal-close2">닫기</button>' +
          '<button type="button" class="schedule-diff-btn is-confirm" id="btn-bus-modal-map">경로 지도 보기</button>' +
        '</div>' +
      '</div>';

    document.body.appendChild(modal);
    var closeModal = function () { modal.remove(); };
    modal.addEventListener('click', function (ev) { if (ev.target === modal) closeModal(); });
    document.getElementById('btn-close-bus-modal').addEventListener('click', closeModal);
    document.getElementById('btn-bus-modal-close2').addEventListener('click', closeModal);
    var defaultMapHandler = function () {
      closeModal();
      routeTabMode = 'transit';
      switchNav('route');
    };
    document.getElementById('btn-bus-modal-map').addEventListener('click', defaultMapHandler);

    var planBusLegs = (plan && Array.isArray(plan.legs))
      ? plan.legs.filter(function (leg) { return leg.type === 'bus'; })
      : [];
    if (planBusLegs.length) {
      var modalTitle = document.querySelector('#transit-bus-modal .transit-bus-title');
      var modalEyebrow = document.querySelector('#transit-bus-modal .transit-bus-eyebrow');
      if (modalEyebrow) modalEyebrow.textContent = plan.source === 'naver_transit' ? 'NAVER MAP · 대중교통 경로' : '실시간 버스 안내';
      if (modalTitle) modalTitle.textContent = (plan.origin || originLabel || '현재 위치') + ' → ' + (plan.destination || destLabel || '목적지');
      var planRows = '';
      planBusLegs.forEach(function (leg, idx) {
        var boardCode = leg.boarding_code ? ' <span class="transit-bus-code">' + esc(leg.boarding_code) + '</span>' : '';
        var alightCode = leg.alighting_code ? ' <span class="transit-bus-code">' + esc(leg.alighting_code) + '</span>' : '';
        planRows +=
          '<div class="transit-bus-row">' +
            '<span class="transit-bus-lbl">' + (planBusLegs.length > 1 ? (idx + 1) + '번째 버스' : '타야 할 버스') + '</span>' +
            '<div class="transit-bus-nums"><span class="transit-bus-num">' + esc(leg.line || (leg.vehicle === 'subway' ? '지하철' : '버스')) + '</span></div>' +
            '<strong class="transit-bus-val">' + esc(hhmm(leg.start_at)) + ' 승차 → ' + esc(hhmm(leg.end_at)) + ' 하차 · ' + esc(String(leg.stop_count || 0)) + '정거장</strong>' +
          '</div>' +
          '<div class="transit-bus-row">' +
            '<span class="transit-bus-lbl">승차 정류장</span>' +
            '<strong class="transit-bus-val">' + esc(leg.boarding_stop || leg.from || '') + boardCode + '</strong>' +
            '<span class="transit-bus-sub">하차: ' + esc(leg.alighting_stop || leg.to || '') + alightCode + '</span>' +
          '</div>';
        if (Array.isArray(leg.stops) && leg.stops.length > 2) {
          var stopRows = leg.stops.map(function (stop) {
            return '<div class="transit-bus-stop-row">' +
              '<span>' + esc(stop.name || '') + '</span>' +
              (stop.code ? '<span class="transit-bus-code">' + esc(stop.code) + '</span>' : '') +
              '<span class="transit-bus-stop-time">' + esc(hhmm(stop.departure_at || stop.arrival_at)) + '</span>' +
            '</div>';
          }).join('');
          planRows +=
            '<details class="transit-bus-stops" open>' +
              '<summary>정류장 ' + leg.stops.length + '개</summary>' +
              stopRows +
            '</details>';
        }
      });
      var bodyPlan = document.getElementById('transit-bus-body');
      if (bodyPlan) bodyPlan.innerHTML = planRows;
      var mapBtnPlan = document.getElementById('btn-bus-modal-map');
      if (mapBtnPlan) {
        mapBtnPlan.removeEventListener('click', defaultMapHandler);
        mapBtnPlan.textContent = plan.naver_deep_link ? '네이버 지도에서 보기' : '경로 지도 보기';
        mapBtnPlan.onclick = function () {
          if (plan.naver_deep_link) {
            if (window.PulseNative && typeof window.PulseNative.openExternalUrl === 'function') {
              window.PulseNative.openExternalUrl(plan.naver_deep_link);
            } else if (plan.naver_web_url) {
              window.open(plan.naver_web_url, '_blank', 'noopener');
            }
            closeModal();
          } else {
            closeModal();
            routeTabMode = 'transit';
            switchNav('route');
          }
        };
      }
      return;
    }

    try {
      var q = '/api/route?origin=' + encodeURIComponent(originLabel || '현재 위치') +
              '&destination=' + encodeURIComponent(destLabel || '신부동 터미널') +
              '&mode=transit';
      var r = await fetch(q);
      var data = await r.json();
      var routeData = (data && data.route) || data || {};
      var ts = routeData.transit_schedule || {};
      var buses = Array.isArray(ts.bus_numbers) && ts.bus_numbers.length ? ts.bus_numbers : ['11번', '14번'];
      var busBadges = buses.map(function (num) {
        return '<span class="transit-bus-num">' + esc(num) + '</span>';
      }).join('');
      var bodyEl = document.getElementById('transit-bus-body');
      if (bodyEl) {
        bodyEl.innerHTML =
          '<div class="transit-bus-row">' +
            '<span class="transit-bus-lbl">탑승 정류장 (버정)</span>' +
            '<strong class="transit-bus-val">' + esc(ts.boarding_stop || (originLabel + ' 정류장')) + '</strong>' +
            '<span class="transit-bus-sub">하차: ' + esc(ts.alighting_stop || (destLabel + ' 정류장')) + '</span>' +
          '</div>' +
          '<div class="transit-bus-row">' +
            '<span class="transit-bus-lbl">타야 할 버스</span>' +
            '<div class="transit-bus-nums">' + busBadges + '</div>' +
          '</div>' +
          '<div class="transit-bus-row">' +
            '<span class="transit-bus-lbl">오는 시간</span>' +
            '<strong class="transit-bus-val is-accent">' + esc(String(ts.next_bus_in_min || 5)) + '분 후 도착 (' + esc(ts.next_bus_at || '') + ')</strong>' +
            '<span class="transit-bus-sub">다음 버스 ' + esc(ts.following_bus_at || '') + ' · 배차 ' + esc(String(ts.headway_min || 10)) + '분 간격</span>' +
          '</div>' +
          '<div class="transit-bus-row">' +
            '<span class="transit-bus-lbl">예상 이동</span>' +
            '<strong class="transit-bus-val">' + esc(ts.recommended_departure_at || '') + ' 출발 → ' + esc(ts.estimated_arrival_at || '') + ' 도착 (약 ' + esc(String(routeData.duration_minutes || 20)) + '분)</strong>' +
          '</div>';
      }
    } catch (_err) {
      var bodyErr = document.getElementById('transit-bus-body');
      if (bodyErr) bodyErr.innerHTML = '<div class="transit-bus-loading">버스 정보를 불러오지 못했어요.</div>';
    }
  }

  var lastFloatOriginEl = null;

  function closeFloatingApptCard() {
    var backdrop = document.getElementById('appt-float-backdrop');
    var floatCard = document.getElementById('appt-float-card');
    if (!backdrop || backdrop.classList.contains('hidden')) return;
    backdrop.classList.remove('is-open');
    if (floatCard && lastFloatOriginEl && document.body.contains(lastFloatOriginEl)) {
      var first = floatCard.getBoundingClientRect();
      var target = lastFloatOriginEl.getBoundingClientRect();
      var dx = (target.left + target.width * 0.5) - (first.left + first.width * 0.5);
      var dy = (target.top + target.height * 0.5) - (first.top + first.height * 0.5);
      var sx = target.width / Math.max(1, first.width);
      var sy = target.height / Math.max(1, first.height);
      floatCard.style.transition = 'transform 0.34s cubic-bezier(0.32, 0.72, 0, 1), opacity 0.24s ease';
      floatCard.style.transform = 'translate3d(' + dx.toFixed(1) + 'px,' + dy.toFixed(1) + 'px,0) scale(' + sx.toFixed(3) + ',' + sy.toFixed(3) + ')';
      floatCard.style.opacity = '0.2';
    }
    setTimeout(function () {
      if (!backdrop.classList.contains('is-open')) {
        backdrop.classList.add('hidden');
        if (floatCard) {
          floatCard.style.transition = '';
          floatCard.style.transform = '';
          floatCard.style.opacity = '';
        }
      }
    }, 460);
  }

  var LOCAL_NOTIFS_KEY = 'haru_local_notifications';

  function maskNotificationForAI(text, sender, room) {
    var masked = String(text || '');
    masked = masked.replace(/01[016789]-?\d{3,4}-?\d{4}/g, '[연락처]');
    masked = masked.replace(/\d{2,6}-\d{2,6}-\d{2,8}/g, '[계좌번호]');
    masked = masked.replace(/\d{4}-\d{4}-\d{4}-\d{4}/g, '[카드번호]');
    masked = masked.replace(/잔액\s*[0-9,]+\s*원/g, '잔액 [비공개]');
    return {
      masked_text: masked,
      masked_sender: sender ? (String(sender).slice(0, 1) + 'OO') : '지인',
      masked_room: room ? (String(room).slice(0, 1) + 'OO') : '대화방'
    };
  }

  function saveLocalNotification(rawObj) {
    try {
      var list = JSON.parse(localStorage.getItem(LOCAL_NOTIFS_KEY) || '[]');
      list.unshift({
        id: rawObj.id || ('loc_' + Date.now()),
        sender: rawObj.sender || '',
        room_title: rawObj.room_title || '',
        text: rawObj.text || '',
        timestamp: rawObj.timestamp || new Date().toISOString()
      });
      localStorage.setItem(LOCAL_NOTIFS_KEY, JSON.stringify(list.slice(0, 40)));
    } catch (_) {}
  }

  function getLocalNotifications() {
    try {
      return JSON.parse(localStorage.getItem(LOCAL_NOTIFS_KEY) || '[]');
    } catch (_) {
      return [];
    }
  }

  function buildApptEvidenceChatHtml(blk) {
    var notifs = (state && Array.isArray(state.notifications)) ? state.notifications : [];
    var decs = (state && Array.isArray(state.decisions)) ? state.decisions : [];
    var chats = (state && Array.isArray(state.chat_messages)) ? state.chat_messages : [];
    var localNotifs = getLocalNotifications();
    var matchedNotif = null;
    var matchedDec = null;

    for (var i = 0; i < decs.length; i++) {
      var d = decs[i];
      var after = Array.isArray(d.after_blocks) ? d.after_blocks : [];
      var hasBlk = after.some(function (b) { return b && b.id === blk.id; });
      if (hasBlk) {
        matchedDec = d;
        break;
      }
    }
    if (matchedDec && matchedDec.notification_id) {
      matchedNotif = notifs.find(function (n) { return n.id === matchedDec.notification_id; }) || null;
    }
    if (!matchedNotif && blk.related_room && blk.related_room !== 'CAMPUS_PLUGIN') {
      matchedNotif = localNotifs.find(function (n) { return n.room_title === blk.related_room || n.sender === blk.related_room; })
        || notifs.find(function (n) { return n.room_title === blk.related_room || n.sender === blk.related_room; })
        || null;
    }
    if (!matchedNotif && blk.location_name) {
      matchedNotif = localNotifs.find(function (n) {
        var t = String(n.text || '');
        return t.indexOf(blk.location_name) !== -1 || (blk.title && t.indexOf(blk.title) !== -1);
      }) || notifs.find(function (n) {
        var t = String(n.text || '');
        return t.indexOf(blk.location_name) !== -1 || (blk.title && t.indexOf(blk.title) !== -1);
      }) || null;
    }

    var bubbles = [];
    if (matchedNotif) {
      var ts = matchedNotif.timestamp ? String(matchedNotif.timestamp).slice(11, 16) : '';
      bubbles.push('<div class="chat-sys">' + esc((ts ? ts + ' ' : '') + '알림 수신 · ' + (matchedNotif.sender || matchedNotif.room_title || '외부 문자')) + '</div>');
      bubbles.push('<div class="chat-user">' + esc(matchedNotif.text || '') + '</div>');
      if (matchedDec && matchedDec.reason) {
        bubbles.push('<div class="chat-assistant"><div class="chat-assistant-text">' + esc(matchedDec.reason) + '</div></div>');
      }
    } else if (blk.related_room === 'CAMPUS_PLUGIN') {
      bubbles.push('<div class="chat-sys">캠퍼스(에타) 시간표 플러그인 연동</div>');
      bubbles.push('<div class="chat-assistant"><div class="chat-assistant-text">에타 시간표에서 불러온 수업(' + esc(blk.title) + ')이에요.</div></div>');
    } else {
      var locKey = String(blk.location_name || '').trim();
      var titleKey = String(blk.title || '').trim();
      var uMsg = null;
      var aMsg = null;
      for (var c = chats.length - 1; c >= 0; c--) {
        var cm = chats[c];
        if (!uMsg && cm.role === 'user' && ((locKey && cm.content.indexOf(locKey) !== -1) || (titleKey && cm.content.indexOf(titleKey) !== -1))) {
          uMsg = cm;
          if (chats[c + 1] && chats[c + 1].role === 'assistant') aMsg = chats[c + 1];
          break;
        }
      }
      if (uMsg) {
        bubbles.push('<div class="chat-user">' + esc(uMsg.content) + '</div>');
        if (aMsg) {
          bubbles.push('<div class="chat-assistant"><div class="chat-assistant-text">' + esc(String(aMsg.content || '').split('---')[0].trim()) + '</div></div>');
        }
      } else {
        bubbles.push('<div class="chat-sys">직접 추가 또는 AI 등록 일정</div>');
        bubbles.push('<div class="chat-assistant"><div class="chat-assistant-text">' + esc(blk.related_room || (blk.title + ' 일정으로 등록되었어요.')) + '</div></div>');
      }
    }

    return '<div class="appt-float-evidence-box">' +
      '<div class="appt-float-evidence-head">일정 추가 근거 대화</div>' +
      '<div class="appt-float-evidence-chat">' + bubbles.join('') + '</div>' +
    '</div>';
  }

  function openFloatingApptCard(blk, sourceEl) {
    var backdrop = document.getElementById('appt-float-backdrop');
    var floatCard = document.getElementById('appt-float-card');
    if (!backdrop || !floatCard || !blk) return;

    lastFloatOriginEl = sourceEl || null;
    var isTravel = blk.flexibility === 'TRAVEL';
    var dur = minutesBetween(blk.start_time, blk.end_time);
    var dateLabel = esc((blk.date || selectedDate).slice(5).replace('-', '.'));
    var previewing = !!(getLatestPendingDecision() && timelineMode === 'diff');
    var tPlan = (blk.travel_plan && Array.isArray(blk.travel_plan.legs) && blk.travel_plan.legs.length)
      ? blk.travel_plan : null;
    var linkedPlan = !isTravel && !tPlan ? getLinkedTravelPlan(blk) : null;
    var autoPlanHtml = '';
    if (tPlan) {
      autoPlanHtml = buildTravelPlanDetailHtml(tPlan, false);
    } else if (linkedPlan) {
      autoPlanHtml = '<div class="appt-linked-plan-label">도착 전 이동</div>' + buildTravelPlanDetailHtml(linkedPlan, true);
    }
    var stMeta = statusMeta(blk.status);
    var statusChip = stMeta ? '<span class="planner-status is-' + stMeta.cls + '">' + stMeta.label + '</span>' : '';
    var summaryHtml =
      '<div class="appt-float-summary">' +
        '<div class="appt-float-summary-row">' +
          '<span class="appt-float-summary-icon"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg></span>' +
          '<span class="appt-float-summary-main">' + hhmm(blk.start_time) + ' – ' + hhmm(blk.end_time) + '</span>' +
          (dur ? '<span class="appt-float-summary-chip">' + dur + '</span>' : '') +
          statusChip +
        '</div>' +
        (blk.location_name ? (
          '<div class="appt-float-summary-row">' +
            '<span class="appt-float-summary-icon"><svg viewBox="0 0 24 24"><path d="M12 21s7-5.6 7-12a7 7 0 1 0-14 0c0 6.4 7 12 7 12Z"/><circle cx="12" cy="9" r="2.4"/></svg></span>' +
            '<span class="appt-float-summary-main is-loc">' + esc(blk.location_name) + '</span>' +
          '</div>'
        ) : '') +
      '</div>' +
      (previewing ? '<div class="appt-float-preview-note">변경안 미리보기 중이에요. 반영하거나 “기존”을 선택한 뒤 수정할 수 있어요.</div>' : '');

    var actionsHtml = '<div class="appt-float-actions">';
    if (previewing || isTravel) {
      actionsHtml += '<button type="button" class="appt-float-btn is-primary is-full" id="btn-float-pickle">하루에게 시간·동선 조율 물어보기</button>';
    } else {
      actionsHtml +=
        '<button type="button" class="appt-float-btn is-primary is-full" id="btn-float-edit">시간·장소 수정</button>' +
        '<button type="button" class="appt-float-btn" id="btn-float-pickle">하루에게 조율 물어보기</button>' +
        '<button type="button" class="appt-float-btn is-danger" id="btn-float-delete">일정 삭제</button>';
    }
    actionsHtml += '</div>';

    floatCard.innerHTML =
      '<div>' +
        '<div class="appt-float-head">' +
          '<span class="planner-tag">' + dateLabel + '</span>' +
          '<button type="button" class="circle-icon-btn sm" id="btn-close-appt-float" aria-label="닫기">' +
            '<svg viewBox="0 0 24 24"><path d="M18 6L6 18M6 6l12 12"/></svg>' +
          '</button>' +
        '</div>' +
        '<h2 class="appt-float-title">' + esc(blk.title) + '</h2>' +
      '</div>' +
      summaryHtml +
      autoPlanHtml +
      '<div class="appt-float-tab-seg" id="appt-float-view-seg">' +
        '<button type="button" class="appt-float-tab-btn is-active" data-float-tab="map">지도 보기</button>' +
        '<button type="button" class="appt-float-tab-btn" data-float-tab="evidence">근거 대화</button>' +
      '</div>' +
      '<div class="hidden" id="appt-float-evidence-wrap">' + buildApptEvidenceChatHtml(blk) + '</div>' +
      (blk.location_name ? (
        '<div class="appt-float-route-box" id="appt-float-route-box">' +
          '<div class="chat-concept-b-map-card">' +
            '<div class="chat-concept-b-map" id="appt-float-map"></div>' +
          '</div>' +
          '<div class="appt-float-bus-pill hidden" id="appt-float-bus-pill"></div>' +
          '<div class="naver-mode-seg" id="appt-float-mode-seg">' +
            '<button type="button" class="naver-mode-btn is-active" data-mode="transit"><span class="mode-lbl">대중교통</span><span class="mode-min" id="appt-mode-transit">--분</span></button>' +
            '<button type="button" class="naver-mode-btn" data-mode="taxi"><span class="mode-lbl">택시</span><span class="mode-min" id="appt-mode-taxi">--분</span></button>' +
            '<button type="button" class="naver-mode-btn" data-mode="walk"><span class="mode-lbl">도보</span><span class="mode-min" id="appt-mode-walk">--분</span></button>' +
          '</div>' +
          '<div class="appt-float-steps" id="appt-float-steps">실제 도로·보도 경로를 불러오는 중...</div>' +
        '</div>'
      ) : '') +
      actionsHtml;
    bindGuidanceBanner(floatCard);

    var firstRect = sourceEl ? sourceEl.getBoundingClientRect() : null;
    backdrop.classList.remove('hidden');
    floatCard.style.transition = 'none';
    floatCard.style.transform = '';
    floatCard.style.opacity = '1';

    if (firstRect && firstRect.width) {
      var lastRect = floatCard.getBoundingClientRect();
      var dx = (firstRect.left + firstRect.width * 0.5) - (lastRect.left + lastRect.width * 0.5);
      var dy = (firstRect.top + firstRect.height * 0.5) - (lastRect.top + lastRect.height * 0.5);
      var sx = firstRect.width / Math.max(1, lastRect.width);
      var sy = firstRect.height / Math.max(1, lastRect.height);
      floatCard.style.transform = 'translate3d(' + dx.toFixed(1) + 'px,' + dy.toFixed(1) + 'px,0) scale(' + sx.toFixed(3) + ',' + sy.toFixed(3) + ')';
    }

    requestAnimationFrame(function () {
      backdrop.classList.add('is-open');
      requestAnimationFrame(function () {
        floatCard.style.transition = 'transform 0.58s cubic-bezier(0.32, 0.72, 0, 1), opacity 0.34s ease';
        floatCard.style.transform = 'translate3d(0,0,0) scale(1,1)';
      });
    });

    document.getElementById('btn-close-appt-float').addEventListener('click', closeFloatingApptCard);
    var floatViewSeg = document.getElementById('appt-float-view-seg');
    var floatRouteWrap = document.getElementById('appt-float-route-box');
    var floatEvWrap = document.getElementById('appt-float-evidence-wrap');
    if (floatViewSeg) {
      Array.prototype.forEach.call(floatViewSeg.querySelectorAll('.appt-float-tab-btn'), function (tabBtn) {
        tabBtn.addEventListener('click', function () {
          var targetTab = tabBtn.dataset.floatTab || 'map';
          Array.prototype.forEach.call(floatViewSeg.querySelectorAll('.appt-float-tab-btn'), function (b) {
            b.classList.toggle('is-active', b.dataset.floatTab === targetTab);
          });
          if (targetTab === 'evidence') {
            if (floatRouteWrap) floatRouteWrap.classList.add('hidden');
            if (floatEvWrap) floatEvWrap.classList.remove('hidden');
          } else {
            if (floatEvWrap) floatEvWrap.classList.add('hidden');
            if (floatRouteWrap) floatRouteWrap.classList.remove('hidden');
          }
        });
      });
    }
    if (blk.location_name) {
      (function () {
        var originLbl = (isTravel && tPlan && tPlan.origin)
          ? tPlan.origin
          : ((state && state.user_location && state.user_location.label) || '현재 위치');
        var routeDestLabel = (isTravel && tPlan && tPlan.destination) ? tPlan.destination : blk.location_name;
        var busPill = document.getElementById('appt-float-bus-pill');
        var stepsEl = document.getElementById('appt-float-steps');
        var mapHost = document.getElementById('appt-float-map');
        var segWrap = document.getElementById('appt-float-mode-seg');
        var activeFloatMode = (tPlan && tPlan.mode === 'TAXI')
          ? 'taxi'
          : (tPlan && tPlan.mode === 'WALK')
            ? 'walk'
            : ((blk.title && blk.title.indexOf('택시') !== -1) ? 'taxi' : ((blk.title && blk.title.indexOf('도보') !== -1) ? 'walk' : 'transit'));
        var activeStepIdx = -1;
        var cmpData = null;

        function renderFloatRoute(modeKey, stepIdx) {
          if (!cmpData || !cmpData[modeKey]) return;
          if (modeKey !== activeFloatMode) {
            activeStepIdx = -1;
          } else if (typeof stepIdx === 'number') {
            activeStepIdx = stepIdx;
          }
          activeFloatMode = modeKey;
          var rObj = cmpData[modeKey];
          if (segWrap) {
            Array.prototype.forEach.call(segWrap.querySelectorAll('.naver-mode-btn'), function (b) {
              b.classList.toggle('is-active', b.dataset.mode === modeKey);
            });
          }
          if (busPill) {
            var ts = rObj.transit_schedule;
            if (modeKey === 'transit' && ts && ts.next_bus_at) {
              busPill.textContent = '다음 버스 ' + ts.next_bus_at + ' (' + ts.next_bus_in_min + '분 후 · 배차 ' + ts.headway_min + '분) · 추천 출발 ' + ts.recommended_departure_at;
              busPill.classList.remove('hidden');
            } else if (modeKey === 'taxi' && Number(rObj.taxi_fare) > 0) {
              busPill.textContent = '예상 택시비 약 ' + Number(rObj.taxi_fare).toLocaleString() + '원 · 약 ' + (Number(rObj.duration_minutes) || 0) + '분';
              busPill.classList.remove('hidden');
            } else if (modeKey === 'walk') {
              busPill.textContent = '도보 이동 · 약 ' + (Number(rObj.duration_minutes) || 0) + '분 (' + Number(rObj.distance_km || 0).toFixed(1) + 'km)';
              busPill.classList.remove('hidden');
            } else {
              busPill.classList.add('hidden');
            }
          }
          if (stepsEl) {
            var gs = Array.isArray(rObj.guide_steps) ? rObj.guide_steps : [];
            if (gs.length) {
              stepsEl.innerHTML = gs.slice(0, 5).map(function (st, idx) {
                var isAct = idx === activeStepIdx ? ' is-active' : '';
                var distStr = Number(st.distance_m) > 0 ? '<span class="appt-step-dist">' + Number(st.distance_m) + 'm</span>' : '';
                return '<button type="button" class="appt-float-step-row' + isAct + '" data-step-idx="' + idx + '"><span class="appt-step-num">' + (idx + 1) + '</span><span class="appt-step-txt">' + esc(st.instructions) + '</span>' + distStr + '</button>';
              }).join('');
              Array.prototype.forEach.call(stepsEl.querySelectorAll('.appt-float-step-row'), function (btn) {
                btn.addEventListener('click', function () {
                  var clickedIdx = Number(btn.dataset.stepIdx);
                  var nextIdx = (clickedIdx === activeStepIdx) ? -1 : clickedIdx;
                  renderFloatRoute(activeFloatMode, nextIdx);
                });
              });
            } else {
              stepsEl.textContent = originLbl + ' → ' + routeDestLabel + ' (' + Number(rObj.duration_minutes || 0) + '분)';
            }
          }
          if (mapHost && typeof window.renderNaverMapInto === 'function') {
            window.renderNaverMapInto(mapHost, rObj, modeKey, activeStepIdx);
          }
        }

        if (segWrap) {
          Array.prototype.forEach.call(segWrap.querySelectorAll('.naver-mode-btn'), function (b) {
            b.addEventListener('click', function () {
              renderFloatRoute(b.dataset.mode || 'transit');
            });
          });
        }

        fetch('/api/route/compare?destination=' + encodeURIComponent(routeDestLabel) + '&origin=' + encodeURIComponent(originLbl))
          .then(function (resp) { return resp.json(); })
          .then(function (cmp) {
            cmpData = cmp;
            if (cmp && cmp.transit) {
              var mt = document.getElementById('appt-mode-transit');
              var mx = document.getElementById('appt-mode-taxi');
              var mw = document.getElementById('appt-mode-walk');
              if (mt && cmp.transit) mt.textContent = cmp.transit.duration_minutes + '분';
              if (mx && cmp.taxi) mx.textContent = cmp.taxi.duration_minutes + '분';
              if (mw && cmp.walk) mw.textContent = cmp.walk.duration_minutes + '분';
              renderFloatRoute(activeFloatMode);
            }
          })
          .catch(function () {
            if (stepsEl) stepsEl.textContent = '경로 정보를 불러오지 못했어요.';
          });
      })();
    }
    document.getElementById('btn-float-pickle').addEventListener('click', function () {
      closeFloatingApptCard();
      openChatSheet(true);
      if (window.PulseChat && window.PulseChat.sendStreamMessage) {
        window.PulseChat.sendStreamMessage(blk.title + ' 일정이나 동선 조정할 부분 있어?');
      }
    });
    var editBtn = document.getElementById('btn-float-edit');
    if (editBtn) {
      editBtn.addEventListener('click', function () {
        closeFloatingApptCard();
        openScheduleEditor(blk, blk.date || selectedDate);
      });
    }
    var delBtn = document.getElementById('btn-float-delete');
    if (delBtn) {
      delBtn.addEventListener('click', async function () {
        setBusy(delBtn, true, '삭제 중...');
        try {
          var res = await apiDelete('/api/schedule/' + encodeURIComponent(blk.id));
          state = res.state;
          closeFloatingApptCard();
          renderAll();
          showToast('일정을 삭제했습니다.');
        } catch (err) {
          showToast('삭제 실패: ' + err.message);
          setBusy(delBtn, false);
        }
      });
    }
  }

  function syncTimelineFade() {
    var el = document.getElementById('timeline-container');
    if (!el) return;
    var overflowing = el.scrollHeight - el.clientHeight > 4;
    var atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 4;
    el.classList.toggle('is-overflowing', overflowing && !atBottom);
  }

  function renderProfileControls() {
    var heroPillText = document.getElementById('hero-profile-text');
    var listEl = document.getElementById('profile-list');
    var active = state && state.active_profile;

    if (heroPillText && active) {
      heroPillText.textContent = active.preferred_transport === 'TAXI_ALLOWED' ? '택시 허용' : '대중교통';
    }

    if (listEl && state && state.profiles) {
      listEl.innerHTML = '';
      state.profiles.forEach(function (p) {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'profile-card' + (p.is_active ? ' is-active' : '');
        btn.innerHTML =
          '<div class="profile-name">' + esc(p.name) + '</div>' +
          '<div class="profile-meta">' + (p.preferred_transport === 'TAXI_ALLOWED' ? 'TAXI' : 'TRANSIT') + ' · 버퍼 ' + p.buffer_minutes + '분</div>';
        btn.addEventListener('click', function () {
          selectProfile(p.profile_id);
        });
        listEl.appendChild(btn);
      });
    }
  }

  function renderScenarios() {
    var listEl = document.getElementById('scenario-list');
    if (!listEl) return;
    listEl.innerHTML = '';

    scenarios.forEach(function (sc) {
      var row = document.createElement('div');
      row.className = 'scenario-row';
      row.setAttribute('data-scenario-id', sc.id);

      var preview = (sc.notifications && sc.notifications[0] && sc.notifications[0].text) || sc.description || '';
      row.innerHTML =
        '<div class="scenario-info">' +
          '<div class="scenario-title-line"><span class="scenario-num">' + esc(sc.number) + '</span><span>' + esc(sc.title) + '</span></div>' +
          '<div class="scenario-preview">' + esc(preview) + '</div>' +
        '</div>';

      var runBtn = document.createElement('button');
      runBtn.type = 'button';
      runBtn.className = 'top-chip-btn';
      runBtn.textContent = '실행';
      runBtn.addEventListener('click', function () {
        runScenario(sc.id);
      });
      row.appendChild(runBtn);
      listEl.appendChild(row);
    });
  }

  function renderTraces() {
    var listEl = document.getElementById('trace-list');
    if (!listEl || !state) return;
    var decs = state.decisions || [];
    if (!decs.length) {
      listEl.innerHTML = '<div class="chat-sys">실행 기록이 없습니다.</div>';
      return;
    }
    listEl.innerHTML = '';
    decs.slice(0, 10).forEach(function (d) {
      var item = document.createElement('div');
      item.className = 'trace-item';
      item.innerHTML =
        '<div style="min-width:0;flex:1;">' +
          '<div class="mono" style="font-size:11px;font-weight:600;">' + esc(d.decision_type) + ' · ' + Number(d.confidence || 0).toFixed(2) + '</div>' +
          '<div style="font-size:11px;color:#686A72;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">' + esc(d.reason) + '</div>' +
        '</div>' +
        '<a class="trace-link" href="/api/traces/' + encodeURIComponent(d.id) + '" target="_blank" rel="noopener">JSON</a>';
      listEl.appendChild(item);
    });
  }

  function renderAll() {
    if (!state) return;

    var statusEl = document.getElementById('header-status-text');
    if (statusEl) {
      statusEl.textContent = (state.deepseek_model || 'deepseek-v4.1-flash') + ' · map:' + (state.routing_mode || 'mock');
    }

    renderProfileControls();
    renderWeekStrip();
    if (monthDrawerOpen) renderMonthDrawer();
    renderTimeline();
    renderAdherenceBanner();
    renderHabits();
    renderTraces();
    if (activeNav === 'route') renderRouteTab();

    var subEl = document.getElementById('hero-sub-text');
    var dotEl = document.getElementById('hero-dot');
    var pendingForSub = getLatestPendingDecision();
    var lastDecision = getLatestDecision();
    if (subEl) {
      if (pendingForSub) {
        subEl.textContent = '변경 제안 도착';
      } else if (lastDecision && lastDecision.approval_status === 'APPROVED') {
        subEl.textContent = '일정 반영 완료';
      } else if (lastDecision && lastDecision.approval_status === 'REJECTED') {
        subEl.textContent = '기존 일정 유지';
      } else if (lastDecision && lastDecision.decision_type === 'HOLD') {
        subEl.textContent = '확인 필요';
      } else {
        subEl.textContent = '대기 중';
      }
    }
    if (dotEl) {
      var isHold = !pendingForSub && !!lastDecision && lastDecision.decision_type === 'HOLD';
      dotEl.classList.toggle('is-pending', !!pendingForSub);
      dotEl.classList.toggle('is-approved', !pendingForSub && !!lastDecision && lastDecision.approval_status === 'APPROVED');
      dotEl.classList.toggle('is-hold', isHold);
    }

    var latest = getLatestDecision();
    var routeInfo = latest && latest.route_info ? latest.route_info : currentRouteInfo;
    if (window.PulseMap) {
      window.PulseMap.renderRoute(routeInfo, state.schedule_blocks || [], state);
    }

    var decById = {};
    (state.decisions || []).forEach(function (d) {
      decById[d.id] = d;
    });
    if (window.PulseChat) {
      window.PulseChat.renderMessages(state.chat_messages || [], decById, state);
    }

    syncOrbFromState();
    maybeAutoOpenOnboarding();
  }

  var DOW_KO = ['일', '월', '화', '수', '목', '금', '토'];
  var DOW_EN = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'];
  var MONTH_EN = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'];

  function formatDateStr(y, m, d) {
    return y + '-' + pad2(m) + '-' + pad2(d);
  }

  function dayDotsHtml(dayBlocks, limit) {
    if (!dayBlocks || !dayBlocks.length) return '';
    var maxDots = limit || 3;
    var dots = '';
    for (var i = 0; i < dayBlocks.length && i < maxDots; i++) {
      var b = dayBlocks[i];
      var cls = b.status === 'COMPLETED' ? 'completed'
        : b.flexibility === 'TRAVEL' ? 'travel'
        : b.flexibility === 'SOFT' ? 'soft' : 'hard';
      dots += '<i class="day-dot is-' + cls + '" style="--d:' + i + '"></i>';
    }
    return '<span class="day-dots" aria-hidden="true">' + dots + '</span>';
  }

  var currentStripKey = '';

  function positionWeekIndicator(animate) {
    var strip = document.getElementById('week-strip');
    if (!strip) return;
    var indicator = strip.querySelector('.week-active-indicator');
    var selBtn = strip.querySelector('.day-pill.is-selected');
    if (!indicator || !selBtn) {
      if (indicator) indicator.style.opacity = '0';
      return;
    }
    if (!animate) indicator.style.transition = 'none';
    indicator.style.opacity = '1';
    indicator.style.width = selBtn.offsetWidth + 'px';
    indicator.style.height = selBtn.offsetHeight + 'px';
    indicator.style.transform = 'translate3d(' + selBtn.offsetLeft + 'px, ' + selBtn.offsetTop + 'px, 0)';
    if (!animate) {
      void indicator.offsetWidth;
      indicator.style.transition = '';
    }
  }

  var weekStripAutoScrolling = false;

  function centerWeekPill(smooth) {
    var strip = document.getElementById('week-strip');
    if (!strip) return;
    var active = strip.querySelector('.day-pill.is-selected');
    if (!active) return;
    weekStripAutoScrolling = true;
    var targetLeft = active.offsetLeft - (strip.clientWidth - active.offsetWidth) / 2;
    strip.scrollTo({ left: Math.max(0, targetLeft), behavior: smooth ? 'smooth' : 'auto' });
    setTimeout(function () { weekStripAutoScrolling = false; }, smooth ? 380 : 60);
  }

  function renderWeekStrip() {
    var strip = document.getElementById('week-strip');
    if (!strip) return;
    var parts = selectedDate.split('-');
    var selY = parseInt(parts[0], 10);
    var selM = parseInt(parts[1], 10);
    var daysInSelMonth = new Date(selY, selM, 0).getDate();
    var dateMap = getScheduleDateMap((state && state.schedule_blocks) || []);
    var scheduleKey = Object.keys(dateMap).sort().map(function (d) {
      return d + ':' + dateMap[d].length + ':' + dateMap[d].map(function (b) { return b.flexibility + b.status; }).join('.');
    }).join('|');
    var stripKey = selY + '-' + selM + '|' + scheduleKey + '|' + TODAY;
    var existingMatch = strip.querySelector('.day-pill[data-date="' + selectedDate + '"]');
    if (existingMatch && currentStripKey === stripKey) {
      strip.querySelectorAll('.day-pill[data-date]').forEach(function (btn) {
        btn.classList.toggle('is-selected', btn.getAttribute('data-date') === selectedDate);
      });
      requestAnimationFrame(function () {
        positionWeekIndicator(true);
        centerWeekPill(true);
      });
      return;
    }

    currentStripKey = stripKey;

    var html = '<div class="week-active-indicator" aria-hidden="true"></div>';
    for (var d = 1; d <= daysInSelMonth; d++) {
      var dateStr = formatDateStr(selY, selM, d);
      var dowIdx = new Date(selY, selM - 1, d).getDay();
      var cls = 'day-pill';
      if (isToday(dateStr)) cls += ' is-today';
      if (dateStr === selectedDate) cls += ' is-selected';
      if (dowIdx === 0) cls += ' is-sun';
      else if (dowIdx === 6) cls += ' is-sat';
      var count = dateMap[dateStr] ? dateMap[dateStr].length : 0;
      html +=
        '<button type="button" class="' + cls + '" data-day="' + d + '" data-date="' + dateStr + '" aria-label="' + selM + '월 ' + d + '일 ' + DOW_KO[dowIdx] + '요일' + (count ? ', 일정 ' + count + '개' : '') + '">' +
          '<span>' + DOW_KO[dowIdx] + '</span>' +
          '<span class="day-num">' + d + '</span>' +
          dayDotsHtml(dateMap[dateStr], 3) +
        '</button>';
    }
    strip.innerHTML = html;

    strip.querySelectorAll('.day-pill[data-date]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        selectDay(btn.getAttribute('data-date'));
      });
    });

    requestAnimationFrame(function () {
      positionWeekIndicator(false);
      centerWeekPill(false);
    });
  }

  function renderMonthDrawer() {
    var titleEl = document.getElementById('month-drawer-title');
    var gridEl = document.getElementById('month-grid');
    if (!titleEl || !gridEl) return;
    titleEl.textContent = viewYear + '년 ' + viewMonth + '월';

    var firstDow = new Date(viewYear, viewMonth - 1, 1).getDay();
    var daysInMonth = new Date(viewYear, viewMonth, 0).getDate();
    var dateMap = getScheduleDateMap((state && state.schedule_blocks) || []);
    var html = '';

    for (var i = 0; i < firstDow; i++) {
      html += '<div class="day-pill is-empty" aria-hidden="true"></div>';
    }
    for (var d = 1; d <= daysInMonth; d++) {
      var dateStr = formatDateStr(viewYear, viewMonth, d);
      var dowIdx = new Date(viewYear, viewMonth - 1, d).getDay();
      var cls = 'day-pill';
      if (isToday(dateStr)) cls += ' is-today';
      if (dateStr === selectedDate) cls += ' is-selected';
      if (dowIdx === 0) cls += ' is-sun';
      else if (dowIdx === 6) cls += ' is-sat';
      var count = dateMap[dateStr] ? dateMap[dateStr].length : 0;
      html +=
        '<button type="button" class="' + cls + '" style="--i:' + d + '" data-date="' + dateStr + '" aria-label="' + viewMonth + '월 ' + d + '일 ' + DOW_KO[dowIdx] + '요일' + (count ? ', 일정 ' + count + '개' : '') + '">' +
          '<span class="day-num">' + d + '</span>' +
          dayDotsHtml(dateMap[dateStr], 3) +
        '</button>';
    }
    gridEl.innerHTML = html;
    gridEl.querySelectorAll('.day-pill[data-date]').forEach(function (cell) {
      cell.addEventListener('click', function () {
        selectDay(cell.getAttribute('data-date'));
        toggleMonthDrawer(false);
      });
    });
  }

  function toggleMonthDrawer(forceOpen) {
    monthDrawerOpen = typeof forceOpen === 'boolean' ? forceOpen : !monthDrawerOpen;
    var strip = document.getElementById('week-strip');
    var drawer = document.getElementById('month-calendar-drawer');
    var toggleBtn = document.getElementById('btn-month-toggle');
    if (strip) strip.classList.toggle('hidden', monthDrawerOpen);
    if (drawer) drawer.classList.toggle('hidden', !monthDrawerOpen);
    if (toggleBtn) toggleBtn.setAttribute('aria-expanded', monthDrawerOpen ? 'true' : 'false');
    if (monthDrawerOpen) renderMonthDrawer();
  }

  function relativeDayTitle(dateStr) {
    var base = new Date(TODAY + 'T00:00:00');
    var target = new Date(dateStr + 'T00:00:00');
    var diffDays = Math.round((target - base) / 86400000);
    if (diffDays === 0) return '오늘';
    if (diffDays === -1) return '어제';
    if (diffDays === 1) return '내일';
    if (diffDays === 2) return '모레';
    if (diffDays < -1) return Math.abs(diffDays) + '일 전';
    var parts = dateStr.split('-');
    return parseInt(parts[1], 10) + '.' + parseInt(parts[2], 10);
  }

  function relativeDayShort(diffDays, dt) {
    if (diffDays === 0) return '오늘';
    if (diffDays === -1) return '어제';
    if (diffDays === 1) return '내일';
    if (diffDays === 2) return '모레';
    if (diffDays < -1) return Math.abs(diffDays) + '일 전';
    return (dt.getMonth() + 1) + '.' + dt.getDate();
  }

  function buildDayWheelItems() {
    var scrollEl = document.getElementById('day-wheel-scroll');
    if (!scrollEl) return;
    var base = new Date(TODAY + 'T00:00:00');
    var html = '';
    for (var offset = -7; offset <= 14; offset++) {
      var dt = new Date(base.getTime() + offset * 86400000);
      var ds = localDateStr(dt);
      var label = relativeDayShort(offset, dt);
      var cls = 'day-wheel-item' + (ds === selectedDate ? ' is-active' : '');
      html += '<button type="button" class="' + cls + '" data-wheel-date="' + ds + '">' + label + '</button>';
    }
    scrollEl.innerHTML = html;

    scrollEl.querySelectorAll('.day-wheel-item').forEach(function (item) {
      item.addEventListener('click', function (e) {
        e.stopPropagation();
        var ds = item.getAttribute('data-wheel-date');
        if (ds) {
          selectDay(ds);
          toggleDayWheel(false);
        }
      });
    });

    var active = scrollEl.querySelector('.day-wheel-item.is-active');
    if (active) {
      scrollEl.scrollTop = active.offsetTop - 38;
    }
  }

  var wheelOpen = false;
  var wheelScrollTimer = null;

  function toggleDayWheel(forceOpen) {
    var pop = document.getElementById('day-wheel-popover');
    var btn = document.getElementById('btn-hero-day-wheel');
    if (!pop || !btn) return;
    wheelOpen = typeof forceOpen === 'boolean' ? forceOpen : !wheelOpen;
    pop.classList.toggle('hidden', !wheelOpen);
    btn.classList.toggle('hidden', wheelOpen);
    btn.setAttribute('aria-expanded', wheelOpen ? 'true' : 'false');
    if (wheelOpen) {
      buildDayWheelItems();
    }
  }

  function triggerTimelinePagination(dir) {
    var tl = document.getElementById('timeline-container');
    if (!tl || !dir) return;
    tl.classList.remove('is-page-next', 'is-page-prev');
    void tl.offsetWidth;
    tl.classList.add(dir === 'next' ? 'is-page-next' : 'is-page-prev');
  }

  function selectDay(dateStr) {
    var prevDate = selectedDate;
    var dir = dateStr > prevDate ? 'next' : dateStr < prevDate ? 'prev' : '';
    selectedDate = dateStr;
    var parts = dateStr.split('-');
    var y = parseInt(parts[0], 10);
    var m = parseInt(parts[1], 10);
    var d = parseInt(parts[2], 10);
    viewYear = y;
    viewMonth = m;

    var dowIdx = new Date(y, m - 1, d).getDay();
    var dateLbl = document.getElementById('header-date-label');
    var eyebrow = document.getElementById('hero-eyebrow');
    var heroTitle = document.getElementById('hero-title');
    if (dateLbl) dateLbl.textContent = m + '.' + pad2(d) + ' · ' + DOW_KO[dowIdx];
    if (eyebrow) eyebrow.textContent = 'PULSEROUTE · ' + DOW_EN[dowIdx] + ' ' + MONTH_EN[m - 1] + ' ' + d;
    if (heroTitle && activeNav === 'schedule') {
      heroTitle.textContent = relativeDayTitle(dateStr);
    }

    renderWeekStrip();
    if (monthDrawerOpen) renderMonthDrawer();
    renderTimeline();
    if (dir) triggerTimelinePagination(dir);
  }

  function openInNaverMap(destName, lat, lng) {
    var query = String(destName || '').trim() || '천안역';
    var webUrl = 'https://m.map.naver.com/?query=' + encodeURIComponent(query) + '&menu=location&app=N&appmarket=N';
    var nmapUrl = (lat && lng)
      ? ('nmap://place?lat=' + lat + '&lng=' + lng + '&name=' + encodeURIComponent(query) + '&appname=com.pulseroute.app')
      : ('nmap://search?query=' + encodeURIComponent(query) + '&appname=com.pulseroute.app');
    if (window.PulseNative && typeof window.PulseNative.openExternalUrl === 'function') {
      try {
        window.PulseNative.openExternalUrl(nmapUrl);
        return;
      } catch (_e) {}
    }
    var opened = window.open(webUrl, '_blank', 'noopener');
    if (!opened) window.location.href = webUrl;
  }

  var navSoulAnim = null;

  function spawnNavSoul(fromTab, toTab) {
    var nav = document.querySelector('.floating-nav');
    var soul = document.getElementById('nav-ink-soul');
    if (!nav || !soul || !fromTab || !toTab || typeof soul.animate !== 'function') return;
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    var navRect = nav.getBoundingClientRect();
    var fromRect = fromTab.getBoundingClientRect();
    var toRect = toTab.getBoundingClientRect();
    if (!navRect.width || !fromRect.width || !toRect.width) return;
    var fromX = fromRect.left + fromRect.width / 2 - navRect.left;
    var toX = toRect.left + toRect.width / 2 - navRect.left;
    var y = fromRect.top + fromRect.height / 2 - navRect.top;
    var dist = toX - fromX;
    if (Math.abs(dist) < 4) return;
    var dir = dist > 0 ? 1 : -1;
    if (navSoulAnim) {
      try { navSoulAnim.cancel(); } catch (_e) {}
      navSoulAnim = null;
    }
    if (typeof soul.getAnimations === 'function') {
      soul.getAnimations().forEach(function (a) {
        try { a.cancel(); } catch (_e) {}
      });
    }
    var skew = -18 * dir;
    var stretch = 2.4 + Math.min(1.4, Math.abs(dist) / 140);
    navSoulAnim = soul.animate([
      { transform: 'translate(' + fromX + 'px,' + y + 'px) translate(-50%,-50%) scale(0.55)', opacity: 0 },
      { transform: 'translate(' + (fromX + dist * 0.14) + 'px,' + (y - 1) + 'px) translate(-50%,-50%) skewX(' + (skew * 0.35) + 'deg) scale(1.2, 0.76)', opacity: 0.9, offset: 0.2 },
      { transform: 'translate(' + (fromX + dist * 0.5) + 'px,' + (y - 4) + 'px) translate(-50%,-50%) skewX(' + skew + 'deg) scale(' + stretch.toFixed(2) + ', 0.38)', opacity: 0.72, offset: 0.52 },
      { transform: 'translate(' + toX + 'px,' + (y - 1) + 'px) translate(-50%,-50%) skewX(' + (skew * -0.2) + 'deg) scale(1.12, 0.82)', opacity: 0.88, offset: 0.82 },
      { transform: 'translate(' + toX + 'px,' + y + 'px) translate(-50%,-50%) scale(0.3)', opacity: 0 }
    ], { duration: 420, easing: 'cubic-bezier(0.33, 0.6, 0.25, 1)' });
    navSoulAnim.onfinish = function () {
      navSoulAnim = null;
    };
  }

  function setActiveNavTab(tabName) {
    var tabs = Array.prototype.slice.call(document.querySelectorAll('.nav-tab'));
    var prev = null;
    var next = null;
    tabs.forEach(function (b) {
      if (b.classList.contains('is-active')) prev = b;
      if (b.getAttribute('data-nav') === tabName) next = b;
    });
    if (!next || prev === next) return;
    if (prev) spawnNavSoul(prev, next);
    tabs.forEach(function (b) {
      b.classList.toggle('is-active', b === next);
    });
  }

  function pulseViewEnter(viewEl) {
    if (!viewEl) return;
    viewEl.classList.remove('view-enter');
    clearTimeout(viewEl._enterTimer);
    requestAnimationFrame(function () {
      viewEl.classList.add('view-enter');
      viewEl._enterTimer = setTimeout(function () {
        viewEl.classList.remove('view-enter');
      }, 300);
    });
  }

  function switchNav(nav, skipStack) {
    if (nav === 'add') {
      openChatSheet(true);
      var qc = document.getElementById('quick-chips');
      if (qc) qc.classList.remove('hidden');
      return;
    }
    if (!skipStack && nav !== 'chat' && nav !== activeNav) {
      navBackStack.push(activeNav || 'schedule');
      if (navBackStack.length > 15) navBackStack.shift();
    }
    var heroRow = document.getElementById('hero-row');
    var viewSched = document.getElementById('view-schedule');
    var viewRoute = document.getElementById('view-route');
    var viewPlugins = document.getElementById('view-plugins');
    var viewPluginDetail = document.getElementById('view-plugin-detail');
    var viewTeams = document.getElementById('view-teams');
    var viewUser = document.getElementById('view-user');
    var viewPeople = document.getElementById('view-people');
    if (nav === 'teams') {
      activeNav = 'teams';
      if (heroRow) heroRow.classList.add('hidden');
      if (viewSched) viewSched.classList.add('hidden');
      if (viewRoute) viewRoute.classList.add('hidden');
      if (viewPlugins) viewPlugins.classList.add('hidden');
      if (viewPluginDetail) viewPluginDetail.classList.add('hidden');
      if (viewUser) viewUser.classList.add('hidden');
      if (viewPeople) viewPeople.classList.add('hidden');
      if (viewTeams) viewTeams.classList.remove('hidden');
      if (window.HaruPlatform) window.HaruPlatform.refreshTeams();
      pulseViewEnter(viewTeams);
      setActiveNavTab('schedule');
      return;
    }
    if (nav === 'user') {
      activeNav = 'user';
      renderUserSheet();
      setActiveNavTab('user');
      if (heroRow) heroRow.classList.add('hidden');
      if (viewSched) viewSched.classList.add('hidden');
      if (viewRoute) viewRoute.classList.add('hidden');
      if (viewPlugins) viewPlugins.classList.add('hidden');
      if (viewPluginDetail) viewPluginDetail.classList.add('hidden');
      if (viewTeams) viewTeams.classList.add('hidden');
      if (viewPeople) viewPeople.classList.add('hidden');
      if (viewUser) viewUser.classList.remove('hidden');
      pulseViewEnter(viewUser);
      return;
    }
    if (nav === 'people') {
      activeNav = 'people';
      setActiveNavTab('user');
      if (heroRow) heroRow.classList.add('hidden');
      if (viewSched) viewSched.classList.add('hidden');
      if (viewRoute) viewRoute.classList.add('hidden');
      if (viewPlugins) viewPlugins.classList.add('hidden');
      if (viewPluginDetail) viewPluginDetail.classList.add('hidden');
      if (viewTeams) viewTeams.classList.add('hidden');
      if (viewUser) viewUser.classList.add('hidden');
      if (viewPeople) viewPeople.classList.remove('hidden');
      if (window.HaruPeople) window.HaruPeople.open();
      pulseViewEnter(viewPeople);
      return;
    }
    if (nav === 'route') {
      activeNav = 'route';
      setActiveNavTab('route');
      if (heroRow) heroRow.classList.add('hidden');
      if (viewSched) viewSched.classList.add('hidden');
      if (viewPlugins) viewPlugins.classList.add('hidden');
      if (viewPluginDetail) viewPluginDetail.classList.add('hidden');
      if (viewTeams) viewTeams.classList.add('hidden');
      if (viewUser) viewUser.classList.add('hidden');
      if (viewPeople) viewPeople.classList.add('hidden');
      if (viewRoute) viewRoute.classList.remove('hidden');
      preloadNaverMapsSdk();
      renderRouteTab();
      if (window.HaruPlatform) window.HaruPlatform.refreshSignalsStatus();
      pulseViewEnter(viewRoute);
      return;
    }
    if (nav === 'plugins') {
      activeNav = 'plugins';
      setActiveNavTab('plugins');
      if (heroRow) heroRow.classList.add('hidden');
      if (viewSched) viewSched.classList.add('hidden');
      if (viewRoute) viewRoute.classList.add('hidden');
      if (viewUser) viewUser.classList.add('hidden');
      if (viewPluginDetail) viewPluginDetail.classList.add('hidden');
      if (viewTeams) viewTeams.classList.add('hidden');
      if (viewPeople) viewPeople.classList.add('hidden');
      if (viewPlugins) viewPlugins.classList.remove('hidden');
      renderPluginsView();
      if (window.HaruPlatform) window.HaruPlatform.onPluginsViewShown();
      pulseViewEnter(viewPlugins);
      return;
    }
    if (nav === 'chat') {
      openChatSheet(true);
      return;
    }
    activeNav = 'schedule';
    if (heroRow) heroRow.classList.remove('hidden');
    if (viewUser) viewUser.classList.add('hidden');
    if (viewRoute) viewRoute.classList.add('hidden');
    if (viewPlugins) viewPlugins.classList.add('hidden');
    if (viewPluginDetail) viewPluginDetail.classList.add('hidden');
    if (viewTeams) viewTeams.classList.add('hidden');
    if (viewPeople) viewPeople.classList.add('hidden');
    if (viewSched) viewSched.classList.remove('hidden');
    requestAnimationFrame(syncTimelineFade);
    var heroTitle = document.getElementById('hero-title');
    if (heroTitle) {
      heroTitle.textContent = isToday(selectedDate) ? '오늘' : (parseInt(selectedDate.slice(5, 7), 10) + '.' + parseInt(selectedDate.slice(8, 10), 10));
    }
    pulseViewEnter(viewSched);
    setActiveNavTab('schedule');
  }

  var routeTabMode = 'transit';
  var routeTabCompare = null;
  var routeTabWired = false;
  var routeTabTargetBlock = null;

  var ROUTE_COORD_FALLBACK = {
    '대학 캠퍼스': { lat: 36.8336, lng: 127.1792 },
    '천안역': { lat: 36.8100, lng: 127.1465 },
    '신부동 터미널': { lat: 36.8195, lng: 127.1565 },
    '집 앞 헬스장': { lat: 36.8280, lng: 127.1420 }
  };

  function validRouteCoord(lat, lng) {
    var nLat = Number(lat);
    var nLng = Number(lng);
    if (!isFinite(nLat) || !isFinite(nLng)) return false;
    return !(nLat === 0 && nLng === 0);
  }

  function blockRouteCoord(block) {
    if (!block) return null;
    if (!validRouteCoord(block.lat, block.lng)) return null;
    return { lat: Number(block.lat), lng: Number(block.lng) };
  }

  function routeFallbackCoords(label, block, useCurrentLocation) {
    var fromBlock = blockRouteCoord(block);
    if (fromBlock) return fromBlock;
    if (useCurrentLocation && state && state.user_location) {
      if (validRouteCoord(state.user_location.lat, state.user_location.lng)) {
        return { lat: Number(state.user_location.lat), lng: Number(state.user_location.lng) };
      }
    }
    return ROUTE_COORD_FALLBACK[label] || null;
  }

  function buildRoutePreview(originLoc, destLoc, originBlk, destBlk, useCurrentLocation) {
    var oCoord = routeFallbackCoords(originLoc, originBlk, useCurrentLocation);
    var dCoord = routeFallbackCoords(destLoc, destBlk, false);
    if (!oCoord || !dCoord) return null;
    return {
      origin: originLoc,
      destination: destLoc,
      mode: 'TRANSIT',
      origin_coord: oCoord,
      dest_coord: dCoord,
      path: [[oCoord.lat, oCoord.lng], [dCoord.lat, dCoord.lng]],
      duration_minutes: 0,
      distance_km: 0,
      _preview: true
    };
  }

  function paintRouteModeMinutes(cmp) {
    if (!cmp) return;
    var mt = document.getElementById('route-tab-transit');
    var mx = document.getElementById('route-tab-taxi');
    var mw = document.getElementById('route-tab-walk');
    if (mt && cmp.transit) mt.textContent = cmp.transit.duration_minutes + '분';
    if (mx && cmp.taxi) mx.textContent = cmp.taxi.duration_minutes + '분';
    if (mw && cmp.walk) mw.textContent = cmp.walk.duration_minutes + '분';
  }

  function renderRouteTab() {
    var legEl = document.getElementById('route-tab-leg-label');
    var mapHost = document.getElementById('route-tab-map');
    var busPill = document.getElementById('route-tab-bus-pill');
    var segWrap = document.getElementById('route-tab-mode-seg');
    var applyBtn = document.getElementById('btn-route-apply-schedule');
    if (!mapHost) return;

    var allBlocks = (state && Array.isArray(state.schedule_blocks)) ? state.schedule_blocks : [];
    var dayBlocks = allBlocks.filter(function (b) {
      return (b.date || selectedDate) === selectedDate && b.flexibility !== 'TRAVEL' && b.location_name;
    }).sort(function (a, b) {
      return String(a.start_time || '').localeCompare(String(b.start_time || ''));
    });

    var curLoc = (state && state.user_location && state.user_location.label) || '현재 위치';
    var originLoc = curLoc;
    var destLoc = '신부동 터미널';
    var legText = '내 위치 → ' + destLoc;
    var originBlk = null;
    var destBlk = null;
    var usesCurrent = true;
    routeTabTargetBlock = null;

    if (dayBlocks.length >= 2) {
      var prevBlk = dayBlocks[dayBlocks.length - 2];
      var nextBlk = dayBlocks[dayBlocks.length - 1];
      originLoc = prevBlk.location_name;
      destLoc = nextBlk.location_name;
      legText = originLoc + ' → ' + destLoc;
      originBlk = prevBlk;
      destBlk = nextBlk;
      usesCurrent = false;
      routeTabTargetBlock = nextBlk;
    } else if (dayBlocks.length === 1) {
      destLoc = dayBlocks[0].location_name;
      legText = '내 위치 → ' + destLoc;
      destBlk = dayBlocks[0];
      routeTabTargetBlock = dayBlocks[0];
    }

    if (legEl) legEl.textContent = legText;

    var preview = buildRoutePreview(originLoc, destLoc, originBlk, destBlk, usesCurrent);
    var coordKey = preview
      ? (Math.round(preview.origin_coord.lat * 1000) + ',' + Math.round(preview.origin_coord.lng * 1000) + ',' +
         Math.round(preview.dest_coord.lat * 1000) + ',' + Math.round(preview.dest_coord.lng * 1000))
      : 'no-coords';
    var routeKey = originLoc + '>' + destLoc + '>' + coordKey;
    routeTabKey = routeKey;

    if (!mapHost._naverMap && !mapHost.querySelector('.route-map-loading')) {
      mapHost.innerHTML = '<div class="route-map-loading"><span></span>지도를 불러오는 중…</div>';
    }

    function paintRouteTabMode(modeKey, force) {
      if (!routeTabCompare || !routeTabCompare[modeKey]) return;
      routeTabMode = modeKey;
      var rObj = routeTabCompare[modeKey];
      if (segWrap) {
        Array.prototype.forEach.call(segWrap.querySelectorAll('.naver-mode-btn'), function (b) {
          b.classList.toggle('is-active', b.dataset.mode === modeKey);
        });
      }
      if (busPill) {
        var ts = rObj.transit_schedule;
        var busPluginOn = isPluginInstalled('bus-eta');
        if (modeKey === 'transit' && ts && ts.next_bus_at) {
          var busPrefix = (busPluginOn && Array.isArray(ts.bus_numbers) && ts.bus_numbers.length)
            ? (ts.bus_numbers.join('·') + ' · ' + ts.boarding_stop + ' · ')
            : '';
          busPill.textContent = busPrefix + '다음 버스 ' + ts.next_bus_at + ' (' + ts.next_bus_in_min + '분 후 · 배차 ' + ts.headway_min + '분) · 추천 출발 ' + ts.recommended_departure_at;
          busPill.classList.remove('hidden');
        } else if (modeKey === 'taxi' && Number(rObj.taxi_fare) > 0) {
          busPill.textContent = '예상 택시비 약 ' + Number(rObj.taxi_fare).toLocaleString() + '원 · 약 ' + (Number(rObj.duration_minutes) || 0) + '분';
          busPill.classList.remove('hidden');
        } else {
          busPill.textContent = '도보 이동 · 약 ' + (Number(rObj.duration_minutes) || 0) + '분 (' + Number(rObj.distance_km || 0).toFixed(1) + 'km)';
          busPill.classList.remove('hidden');
        }
      }
      var paintKey = routeKey + '|real|' + modeKey;
      if (!force && routeTabPaintedKey === paintKey) return;
      routeTabPaintedKey = paintKey;
      if (typeof window.renderNaverMapInto === 'function') {
        window.renderNaverMapInto(mapHost, rObj, modeKey);
      }
    }

    function paintPreview() {
      if (!preview) return;
      var paintKey = routeKey + '|preview|' + routeTabMode;
      if (routeTabPaintedKey === paintKey) return;
      routeTabPaintedKey = paintKey;
      if (segWrap) {
        Array.prototype.forEach.call(segWrap.querySelectorAll('.naver-mode-btn'), function (b) {
          b.classList.toggle('is-active', b.dataset.mode === routeTabMode);
        });
      }
      if (typeof window.renderNaverMapInto === 'function') {
        window.renderNaverMapInto(mapHost, preview, routeTabMode, undefined, true);
      }
    }

    if (!routeTabWired) {
      routeTabWired = true;
      if (segWrap) {
        Array.prototype.forEach.call(segWrap.querySelectorAll('.naver-mode-btn'), function (b) {
          b.addEventListener('click', function () {
            var nextMode = b.dataset.mode || 'transit';
            if (!routeTabCompare) {
              routeTabMode = nextMode;
              paintPreview();
              return;
            }
            paintRouteTabMode(nextMode, true);
          });
        });
      }
      if (applyBtn) {
        applyBtn.addEventListener('click', async function () {
          var currentBlocks = (state && Array.isArray(state.schedule_blocks)) ? state.schedule_blocks : [];
          if (!routeTabCompare || !routeTabCompare[routeTabMode]) return;
          var rObj = routeTabCompare[routeTabMode];
          var modeLbl = routeTabMode === 'taxi' ? '택시' : (routeTabMode === 'walk' ? '도보' : '대중교통');
          setBusy(applyBtn, true, '반영 중...');
          try {
            var travelBlk = currentBlocks.find(function (b) {
              return (b.date || selectedDate) === selectedDate && b.flexibility === 'TRAVEL' && b.location_name === rObj.destination;
            });
            var ts = rObj.transit_schedule;
            var note = (routeTabMode === 'transit' && ts && ts.next_bus_at)
              ? ('다음 버스 ' + ts.next_bus_at + ' · ' + ts.recommended_departure_at + ' 출발 추천')
              : (modeLbl + ' ' + rObj.duration_minutes + '분 (' + rObj.distance_km + 'km)');
            if (travelBlk) {
              var res = await apiPatch('/api/schedule/' + encodeURIComponent(travelBlk.id), {
                title: rObj.destination + ' 이동 (' + modeLbl + ')',
                related_room: note
              });
              state = res.state;
            } else {
              var nowD = new Date();
              var mins = Math.max(1, Number(rObj.duration_minutes) || 15);
              var sHH = String(nowD.getHours()).padStart(2, '0') + ':' + String(nowD.getMinutes()).padStart(2, '0');
              var endD = new Date(nowD.getTime() + mins * 60000);
              var eHH = String(endD.getHours()).padStart(2, '0') + ':' + String(endD.getMinutes()).padStart(2, '0');
              var res2 = await apiPost('/api/schedule', {
                date: selectedDate,
                title: rObj.destination + ' 이동 (' + modeLbl + ')',
                start_time: sHH,
                end_time: eHH,
                flexibility: 'TRAVEL',
                location_name: rObj.destination,
                lat: rObj.dest_coord ? rObj.dest_coord.lat : 0,
                lng: rObj.dest_coord ? rObj.dest_coord.lng : 0,
                related_room: note
              });
              state = res2.state;
            }
            renderAll();
            showToast(modeLbl + ' 경로(' + rObj.duration_minutes + '분)로 시간표를 반영했어요.');
          } catch (err) {
            showToast('반영 실패: ' + err.message);
          } finally {
            setBusy(applyBtn, false);
          }
        });
      }
    }

    // 1) Paint immediately from cache or a straight-line preview while the
    //    route API resolves; never leave the map card blank waiting for it.
    var cachedEntry = routeTabCache[routeKey];
    var nowTs = Date.now();
    var hasCached = !!(cachedEntry && nowTs - cachedEntry.ts < 30000);
    if (hasCached) {
      routeTabCompare = cachedEntry.data;
      paintRouteModeMinutes(routeTabCompare);
      paintRouteTabMode(routeTabMode, routeTabPaintedKey !== routeKey + '|real|' + routeTabMode);
    } else {
      routeTabCompare = null;
      paintPreview();
    }

    // Fresh cache serves route tab switches with no network at all.
    if (hasCached && nowTs - cachedEntry.ts < 12000) return;

    if (routeTabInFlightKey === routeKey && nowTs - routeTabInFlightTs < 12000) {
      if (!routeTabCompare) paintPreview();
      return;
    }
    routeTabInFlightKey = routeKey;
    routeTabInFlightTs = nowTs;
    var requestKey = routeKey;
    var seq = ++routeTabFetchSeq;
    fetch('/api/route/compare?destination=' + encodeURIComponent(destLoc) + '&origin=' + encodeURIComponent(originLoc))
      .then(function (resp) { return resp.ok ? resp.json() : Promise.reject(new Error('HTTP ' + resp.status)); })
      .then(function (cmp) {
        if (requestKey !== routeTabKey || seq !== routeTabFetchSeq) return;
        if (!cmp || !cmp.transit) return;
        routeTabInFlightKey = '';
        routeTabCache[requestKey] = { ts: Date.now(), data: cmp };
        var cacheKeys = Object.keys(routeTabCache);
        if (cacheKeys.length > 12) {
          cacheKeys.slice(0, cacheKeys.length - 12).forEach(function (k) { delete routeTabCache[k]; });
        }
        routeTabCompare = cmp;
        paintRouteModeMinutes(cmp);
        paintRouteTabMode(routeTabMode, true);
      })
      .catch(function () {
        if (requestKey === routeTabKey) routeTabInFlightKey = '';
        if (requestKey === routeTabKey && !routeTabCompare && busPill) {
          busPill.textContent = '경로 정보를 불러오지 못했어요.';
          busPill.classList.remove('hidden');
        }
      });
  }

  var HARU_PLUGINS = [
    {
      id: 'campus-timetable',
      category: '일정 · 기록',
      icon: '🎓',
      name: '캠퍼스',
      desc: '강의실 위치와 수업 종료 시각을 동선 계산에 반영해요.',
      defaultInstalled: false
    },
    {
      id: 'bus-eta',
      category: '이동 · 생활',
      icon: '🚌',
      name: '시내버스 실시간 배차',
      desc: '다음 버스 도착 시각과 배차 간격에 맞춰 출발 알림을 잡아요.',
      defaultInstalled: false
    },
    {
      id: 'toss-notif',
      category: '알림 · 정산',
      icon: '💸',
      name: '토스 알림 분석',
      desc: '토스 결제·송금·정산 알림을 분석해 일정과 소비 장소를 정리해요.',
      defaultInstalled: false
    },
    {
      id: 'call-recorder',
      category: '실험실',
      experimental: true,
      icon: '🎙️',
      name: '통화 녹음 · 필사',
      desc: '통화 녹음을 자동 필사해 약속·장소 변경을 일정표에 바로 반영해요.',
      defaultInstalled: false
    },
    {
      id: 'phone-agent',
      category: '실험실',
      experimental: true,
      icon: '📱',
      name: '화면 자동 제어 · HUD',
      desc: '하루가 화면을 보고 앱 실행·탭·입력을 대신 수행해요.',
      defaultInstalled: false
    },
    {
      id: 'parcel-tracker',
      category: '이동 · 생활',
      icon: '📦',
      name: '택배 · 배달 도착 추적',
      desc: '운송장 번호나 택배 알림을 등록하면 도착 상태를 한눈에 관리해요.',
      defaultInstalled: false
    },
    {
      id: 'weather-outfit',
      category: '이동 · 생활',
      icon: '🌤️',
      name: '실시간 날씨 · 우산 알림',
      desc: '현재 위치의 기온과 강수 확률을 확인해 우산·택시 여부를 알려줘요.',
      defaultInstalled: false
    },
    {
      id: 'morning-briefing',
      category: '알림 · 정산',
      icon: '☀️',
      name: '아침 8시 모닝 브리핑',
      desc: '매일 첫 일정, 출발 시각, 토스 지출 요약을 한 번에 받아봐요.',
      defaultInstalled: false
    },
    {
      id: 'late-shield',
      category: '이동 · 생활',
      icon: '🏃',
      name: '지각 방어 · 택시 전환',
      desc: '늦을 것 같을 때 대중교통 vs 택시 도착 시각과 양해 톡을 바로 만들어요.',
      defaultInstalled: false
    },
    {
      id: 'meeting-links',
      category: '일정 · 기록',
      icon: '💻',
      name: '줌 · 공지 링크 요약',
      desc: '공유받은 URL 링크의 제목과 본문 핵심을 즉시 요약해 일정과 연결해요.',
      defaultInstalled: false
    },
    {
      id: 'google-calendar',
      category: '일정 · 기록',
      icon: '📅',
      name: 'Google 캘린더',
      desc: '구글 캘린더(.ics) 일정을 가져와 PulseRoute 시간표와 동기화해요.',
      defaultInstalled: false
    },
    {
      id: 'notion-sync',
      category: '일정 · 기록',
      icon: '📝',
      name: 'Notion 데이터베이스',
      desc: '노션 할 일·회의록 DB를 연결해 마감과 태스크를 바로 불러와요.',
      defaultInstalled: false
    }
  ];

  var PLUGIN_CATEGORIES = ['일정 · 기록', '이동 · 생활', '알림 · 정산', '실험실'];

  function isPluginInstalled(pluginId) {
    var list = (state && Array.isArray(state.installed_plugins)) ? state.installed_plugins : [];
    return list.indexOf(pluginId) !== -1;
  }

  function renderPluginsView() {
    var listEl = document.getElementById('plugins-list');
    if (!listEl) return;

    listEl.innerHTML = PLUGIN_CATEGORIES.map(function (cat) {
      var groupItems = HARU_PLUGINS.filter(function (p) { return p.category === cat; });
      if (!groupItems.length) return '';
      var cardsHtml = groupItems.map(function (p) {
        var on = isPluginInstalled(p.id);
        return '<div class="plugin-card">' +
          '<div class="plugin-icon-badge">' + p.icon + '</div>' +
          '<div class="plugin-info">' +
            '<div class="plugin-name">' + esc(p.name) + (p.experimental ? '<span class="plugin-lab-badge">\uC2E4\uD5D8\uC2E4</span>' : '') + (on ? '<span class="plugin-installed-dot" aria-label="설치됨"></span>' : '') + '</div>' +
            '<div class="plugin-desc">' + esc(p.desc) + '</div>' +
          '</div>' +
          '<button type="button" class="plugin-install-btn' + (on ? ' is-installed' : '') + '" data-plugin-id="' + p.id + '" data-installed="' + (on ? '1' : '0') + '">' +
            (on ? '설정' : '설치') +
          '</button>' +
        '</div>';
      }).join('');
      return '<div class="plugins-group">' +
        '<div class="plugins-group-title">' + esc(cat) + '</div>' +
        '<div class="plugins-group-list">' + cardsHtml + '</div>' +
      '</div>';
    }).join('');

    Array.prototype.forEach.call(listEl.querySelectorAll('.plugin-install-btn'), function (btn) {
      btn.addEventListener('click', async function () {
        var pid = btn.dataset.pluginId;
        if (btn.dataset.installed === '1') {
          openPluginSettings(pid);
          return;
        }
        var item = HARU_PLUGINS.find(function (x) { return x.id === pid; });
        if (item && item.experimental) {
          var warning = pid === 'phone-agent'
            ? '\uD734\uB300\uD3F0 \uD654\uBA74\uC744 \uC811\uADFC\uC131 \uAD8C\uD55C\uC73C\uB85C \uC81C\uC5B4\uD558\uBA70, \uC0AC\uC6A9\uC790\uAC00 \uC9C1\uC811 \uCF1C\uB294 \uB3D9\uC548\uB9CC \uB3D9\uC791\uD569\uB2C8\uB2E4. \uACB0\uC81C\uB098 \uBE44\uBC00\uBC88\uD638 \uB4F1 \uBBFC\uAC10\uD55C \uD654\uBA74\uC5D0\uC11C\uB294 \uC0AC\uC6A9\uC5D0 \uC8FC\uC758\uD574 \uC8FC\uC138\uC694. \uACC4\uC18D \uC124\uCE58\uD560\uAE4C\uC694?'
            : '\uD1B5\uD654 \uC0C1\uB300\uBC29\uC758 \uB3D9\uC758\uAC00 \uD544\uC694\uD558\uBA70 \uBC95\uC801 \uCC45\uC784\uC740 \uC0AC\uC6A9\uC790\uC5D0\uAC8C \uC788\uC2B5\uB2C8\uB2E4. \uB179\uC74C \uBC0F \uC804\uC0AC \uB370\uC774\uD130\uAC00 \uC11C\uBC84\uC640 \uAE30\uAE30\uC5D0 \uC800\uC7A5\uB429\uB2C8\uB2E4. \uACC4\uC18D \uC124\uCE58\uD560\uAE4C\uC694?';
          if (!window.confirm(warning)) return;
        }
        setBusy(btn, true, '설치 중');
        try {
          var res = await apiPost('/api/plugins/toggle', { plugin_id: pid, enabled: true });
          state = res.state;
          renderAll();
          renderPluginsView();
          showToast((item ? item.name : '플러그인') + '을(를) 설치했어요.');
          if (pid === 'phone-agent') {
            openPluginSettings('phone-agent');
            if (window.PulseNative && typeof window.PulseNative.requestPhoneAgentPermissions === 'function') {
              window.PulseNative.requestPhoneAgentPermissions();
            }
          }
        } catch (err) {
          showToast('오류: ' + err.message);
          setBusy(btn, false);
        }
      });
    });
  }

  function openPluginSettings(pid) {
    var plugin = HARU_PLUGINS.find(function (x) { return x.id === pid; });
    var viewPlugins = document.getElementById('view-plugins');
    var viewDetail = document.getElementById('view-plugin-detail');
    var bodyEl = document.getElementById('plugin-detail-body');
    var backBtn = document.getElementById('btn-plugin-detail-back');
    if (!plugin || !viewDetail || !bodyEl) return;

    if (viewPlugins) viewPlugins.classList.add('hidden');
    viewDetail.classList.remove('hidden');
    if (backBtn) {
      backBtn.onclick = function () {
        viewDetail.classList.add('hidden');
        if (viewPlugins) viewPlugins.classList.remove('hidden');
        renderPluginsView();
      };
    }

    var contentHtml = '';
    if (pid === 'campus-timetable') {
      var campusBlocks = ((state && state.schedule_blocks) || []).filter(function (b) {
        return b.related_room === 'CAMPUS_PLUGIN';
      });
      var clsRows = campusBlocks.map(function (b) {
        return '<div class="plugin-toss-row"><span>' + esc(b.title) + '</span><strong>' + esc(hhmm(b.start_time) + '–' + hhmm(b.end_time)) + '</strong></div>';
      }).join('');
      contentHtml = '<div class="plugin-info-box">오늘 학사 시간표 <strong>' + campusBlocks.length + '건</strong>이 연동되어 있어요.</div>' +
        (clsRows ? '<div class="plugin-toss-list">' + clsRows + '</div>' : '') +
        '<div class="plugin-detail-actions">' +
          '<button type="button" class="plugin-sub-btn" id="btn-campus-sync">시간표 새로고침</button>' +
        '</div>' +
        '<div class="plugin-detail-footer"><button type="button" class="plugin-remove-btn" id="btn-plugin-uninstall">플러그인 제거</button></div>';
    } else if (pid === 'bus-eta') {
      contentHtml = '<div class="plugin-info-box"><div class="plugin-live-badge">실시간 배차 연동 중</div><div>천안 시내버스 노선·정류장 실시간 배차 정보가 경로 탭과 일정 카드에 자동 반영돼요.</div></div>' +
        '<div class="plugin-detail-actions">' +
          '<button type="button" class="plugin-sub-btn" id="btn-bus-open-route">경로 탭 보기</button>' +
        '</div>' +
        '<div class="plugin-detail-footer"><button type="button" class="plugin-remove-btn" id="btn-plugin-uninstall">플러그인 제거</button></div>';
    } else if (pid === 'toss-notif') {
      var tossList = (state && Array.isArray(state.toss_records)) ? state.toss_records : [];
      var seenToss = {};
      var uniqToss = tossList.filter(function (r) {
        var k = String(r.merchant || '') + '|' + String(r.amount || 0) + '|' + String(r.tx_type || '');
        if (seenToss[k]) return false;
        seenToss[k] = true;
        return true;
      });
      var recHtml = uniqToss.slice(0, 5).map(function (r) {
        var amt = Number(r.amount) > 0 ? (Number(r.amount).toLocaleString() + '원') : '';
        return '<div class="plugin-toss-row"><span>' + esc(r.merchant) + '</span><strong>' + esc(amt + ' ' + r.tx_type) + '</strong></div>';
      }).join('');
      contentHtml = '<div class="plugin-toss-input-row">' +
          '<input type="text" class="plugin-toss-input" id="input-toss-sample" value="[토스] 스타벅스 신부동점 12,800원 결제" placeholder="토스 알림 문구 입력" />' +
          '<button type="button" class="plugin-sub-btn" id="btn-toss-analyze">분석</button>' +
        '</div>' +
        (recHtml ? '<div class="plugin-toss-list">' + recHtml + '</div>' : '<div class="plugin-info-box">아직 분석된 토스 알림이 없어요.</div>') +
        '<div class="plugin-toss-input-row">' +
          '<select class="plugin-toss-input" id="select-toss-people">' +
            '<option value="2">2명 정산 (1/2)</option>' +
            '<option value="3">3명 정산 (1/3)</option>' +
            '<option value="4">4명 정산 (1/4)</option>' +
            '<option value="5">5명 정산 (1/5)</option>' +
          '</select>' +
          '<button type="button" class="plugin-sub-btn" id="btn-toss-settlement">정산 초안 만들기</button>' +
        '</div>' +
        '<div class="plugin-info-box hidden" id="toss-settlement-box"></div>' +
        '<div class="plugin-detail-footer"><button type="button" class="plugin-remove-btn" id="btn-plugin-uninstall">플러그인 제거</button></div>';
    } else if (pid === 'call-recorder') {
      var callCfg = null;
      try {
        if (window.PulseNative && typeof window.PulseNative.getCallRecordConfig === 'function') {
          callCfg = JSON.parse(window.PulseNative.getCallRecordConfig() || '{}');
        }
      } catch (_e) { callCfg = null; }
      var callList = (state && Array.isArray(state.call_transcripts)) ? state.call_transcripts : [];
      var callChatPreview = callList.slice(0, 3).map(function (cItem) {
        var cName = String(cItem.caller || '상대방').replace(/^통화\s+/, '');
        var bubbleHtml = '';
        if (Array.isArray(cItem.turns) && cItem.turns.length) {
          bubbleHtml = cItem.turns.slice(0, 12).map(function (t) {
            var isMe = t.speaker === 'me';
            return '<div class="call-bubble-row' + (isMe ? ' is-me' : '') + '">' +
                '<span class="call-speaker-lbl">' + esc(isMe ? '나' : cName) + '</span>' +
                '<div class="call-bubble ' + (isMe ? 'is-me' : 'is-caller') + '">' + esc(t.text || '') + '</div>' +
              '</div>';
          }).join('');
        } else {
          var rawTxt = String(cItem.transcript_text || '');
          var cParts = rawTxt.split(/(?<=[.?!])\s+|\n+/).filter(Boolean);
          if (cParts.length <= 1 && rawTxt.length > 40) {
            cParts = rawTxt.match(/.{1,36}(\s|$)/g) || [rawTxt];
          }
          if (!cParts.length) cParts = [rawTxt];
          bubbleHtml = cParts.slice(0, 8).map(function (pt, idx) {
            var cleanPt = String(pt || '').trim();
            var isMe = cleanPt.indexOf('나:') === 0 || (cleanPt.indexOf(cName + ':') !== 0 && idx % 2 === 1 && cParts.length > 1);
            cleanPt = cleanPt.replace(/^[^:]+:\s*/, '');
            return '<div class="call-bubble-row' + (isMe ? ' is-me' : '') + '">' +
                '<span class="call-speaker-lbl">' + esc(isMe ? '나' : cName) + '</span>' +
                '<div class="call-bubble ' + (isMe ? 'is-me' : 'is-caller') + '">' + esc(cleanPt) + '</div>' +
              '</div>';
          }).join('');
        }
        return '<div class="call-chat-card">' +
            '<div class="call-chat-head"><span class="call-chat-title">🎙️ ' + esc(cName) + ' 통화</span><span class="chat-action-badge">화자 구분</span></div>' +
            '<div class="call-chat-thread">' + bubbleHtml + '</div>' +
          '</div>';
      }).join('');
      var callRows = '';
      var nativeBlock = '';
      if (callCfg && callCfg.isNative) {
        var allPermsOk = callCfg.hasPhonePerm && callCfg.hasMicPerm && callCfg.hasMediaAudioPerm;
        nativeBlock = '<div class="plugin-status-txt" style="margin-bottom:8px;">' +
            '자동 통화 감지: <strong>' + (callCfg.enabled ? '켜짐 (통화 종료 즉시 전사)' : '꺼짐') + '</strong><br>' +
            '권한: 전화(' + (callCfg.hasPhonePerm ? '허용' : '필요') + ') · 마이크(' + (callCfg.hasMicPerm ? '허용' : '필요') + ') · 녹음파일(' + (callCfg.hasMediaAudioPerm ? '허용' : '필요') + ')' +
            (callCfg.lastStatus ? '<br>최근 상태: ' + esc(callCfg.lastStatus) : '') +
          '</div>' +
          '<div class="plugin-detail-actions" style="margin-bottom:8px;">' +
            '<button type="button" class="plugin-sub-btn" id="btn-call-auto-toggle" style="flex:1;">' + (callCfg.enabled ? '자동 녹음·전사 끄기' : '자동 녹음·전사 켜기') + '</button>' +
            (!allPermsOk ? '<button type="button" class="plugin-sub-btn" id="btn-call-grant-perms" style="flex:1;">권한 허용하기</button>' : '<button type="button" class="plugin-sub-btn" id="btn-call-scan-latest" style="flex:1;">방금 통화 바로 전사</button>') +
          '</div>' +
          '<div class="plugin-toss-input-row" style="margin-bottom:8px;">' +
            '<select class="plugin-toss-input" id="select-call-auto-mode">' +
              '<option value="auto"' + (callCfg.mode === 'auto' ? ' selected' : '') + '>자동 (시스템 통화 녹음 우선 + 앱 녹음)</option>' +
              '<option value="system_folder"' + (callCfg.mode === 'system_folder' ? ' selected' : '') + '>시스템 통화 녹음 폴더 감시 (갤럭시 등)</option>' +
              '<option value="app_mic"' + (callCfg.mode === 'app_mic' ? ' selected' : '') + '>앱 자체 자동 녹음 (통화 시작 시)</option>' +
            '</select>' +
          '</div>';
      } else {
        nativeBlock = '<div class="plugin-status-txt" style="margin-bottom:8px;">안드로이드 앱에서는 통화 시작·종료를 자동 감지해 녹음 및 즉시 전사해요. 웹에서는 파일 업로드로 테스트할 수 있어요.</div>';
      }
      contentHtml = nativeBlock +
        '<div class="plugin-toss-input-row">' +
          '<input type="text" class="plugin-toss-input" id="input-call-caller" value="" placeholder="상대방 이름 (미입력 시 파일명 자동 추출)" />' +
          '<button type="button" class="plugin-sub-btn" id="btn-call-record-toggle">수동 테스트 녹음</button>' +
        '</div>' +
        '<div class="plugin-detail-actions">' +
          '<label class="plugin-sub-btn photo-tap-wrap" style="text-align:center;flex:1;">통화 녹음 파일 올리기<input type="file" id="input-call-audio" accept="audio/*,.m4a,.mp3,.wav" class="native-file-overlay" /></label>' +
          '<label class="plugin-sub-btn photo-tap-wrap" style="text-align:center;flex:1;background:rgba(23,20,15,0.08);color:#17140F;">🎙️ 내 목소리 ' + ((state && state.voice_enrolled) ? '재등록' : '등록') + '<input type="file" id="input-voice-enroll" accept="audio/*,.m4a,.mp3,.wav" class="native-file-overlay" /></label>' +
        '</div>' +
        '<div class="plugin-detail-footer"><button type="button" class="plugin-remove-btn" id="btn-plugin-uninstall">플러그인 제거</button></div>' +
        (callChatPreview || '') +
        (callRows ? '<div class="plugin-toss-list">' + callRows + '</div>' : (callChatPreview ? '' : '<div class="plugin-status-txt">통화가 끝나면 자동으로 전사되어 여기에 표시돼요.</div>'));
    } else if (pid === 'parcel-tracker') {
      contentHtml = '<div class="plugin-toss-input-row">' +
          '<input type="text" class="plugin-toss-input" id="input-parcel-no" placeholder="운송장 번호 (예: 654321098765)" />' +
          '<button type="button" class="plugin-sub-btn" id="btn-parcel-add">추적 추가</button>' +
        '</div>' +
        '<div class="plugin-toss-list" id="parcel-list-box"><div class="plugin-info-box">운송장 목록 불러오는 중...</div></div>' +
        '<div class="plugin-detail-footer"><button type="button" class="plugin-remove-btn" id="btn-plugin-uninstall">플러그인 제거</button></div>';
    } else if (pid === 'weather-outfit') {
      contentHtml = '<div class="plugin-weather-hero" id="weather-status-box"><div class="plugin-status-txt">현재 위치 실시간 날씨를 불러오는 중...</div></div>' +
        '<div class="plugin-detail-actions">' +
          '<button type="button" class="plugin-sub-btn" id="btn-weather-refresh">날씨 새로고침</button>' +
        '</div>' +
        '<div class="plugin-detail-footer"><button type="button" class="plugin-remove-btn" id="btn-plugin-uninstall">플러그인 제거</button></div>';
    } else if (pid === 'morning-briefing') {
      contentHtml = '<div class="plugin-info-box">매일 오전 7~11시 사이 첫 일정, 출발 시각, 토스 지출 요약을 자동으로 브리핑해요.</div>' +
        '<div class="plugin-detail-actions">' +
          '<button type="button" class="plugin-sub-btn" id="btn-briefing-now">지금 브리핑 받기</button>' +
        '</div>' +
        '<div class="plugin-detail-footer"><button type="button" class="plugin-remove-btn" id="btn-plugin-uninstall">플러그인 제거</button></div>';
    } else if (pid === 'late-shield') {
      contentHtml = '<div class="plugin-info-box">현재 GPS 위치 기준으로 다음 일정까지 대중교통 vs 택시 도착 시각을 비교하고 지각 양해 톡을 바로 써줘요.</div>' +
        '<div class="plugin-detail-actions">' +
          '<button type="button" class="plugin-sub-btn" id="btn-late-shield-run">지각 대처 실행</button>' +
        '</div>' +
        '<div class="plugin-detail-footer"><button type="button" class="plugin-remove-btn" id="btn-plugin-uninstall">플러그인 제거</button></div>';
    } else if (pid === 'meeting-links') {
      contentHtml = '<div class="plugin-toss-input-row">' +
          '<input type="url" class="plugin-toss-input" id="input-link-url" placeholder="https://... 공지/모임 링크 입력" />' +
          '<button type="button" class="plugin-sub-btn" id="btn-link-summarize">요약</button>' +
        '</div>' +
        '<div class="plugin-summary-card hidden" id="link-summary-box"></div>' +
        '<div class="plugin-detail-footer"><button type="button" class="plugin-remove-btn" id="btn-plugin-uninstall">플러그인 제거</button></div>';
    } else if (pid === 'phone-agent') {
      var hasNativePA = !!(window.PulseNative && typeof window.PulseNative.openPhoneAgent === 'function');
      var paCfg = null;
      try {
        if (window.PulseNative && typeof window.PulseNative.getPhoneAgentConfig === 'function') {
          paCfg = JSON.parse(window.PulseNative.getPhoneAgentConfig() || '{}');
        }
      } catch (_e) { paCfg = null; }
      var paMissing = paCfg && (!paCfg.hasAccessibility || !paCfg.hasOverlay || !paCfg.hasMic);
      var permHtml = paCfg ? (
        '<div class="plugin-toss-list">' +
          '<div class="plugin-toss-row"><span>접근성 서비스 (화면 제어)</span><strong>' + (paCfg.hasAccessibility ? '허용됨' : '필요') + '</strong></div>' +
          '<div class="plugin-toss-row"><span>다른 앱 위에 표시 (HUD)</span><strong>' + (paCfg.hasOverlay ? '허용됨' : '필요') + '</strong></div>' +
          '<div class="plugin-toss-row"><span>마이크 (음성 지시)</span><strong>' + (paCfg.hasMic ? '허용됨' : '필요') + '</strong></div>' +
        '</div>'
      ) : '';
      contentHtml = '<div class="plugin-info-box">' +
          '<div class="plugin-live-badge">' + (hasNativePA ? (paMissing ? '권한 허용 필요' : '채팅 연동 준비됨') : '하루 화면 비서 준비됨') + '</div>' +
          '<div>별도 창을 열지 않아도 <strong>하루 채팅창</strong>에 "에타 열어줘", "크롬에서 날씨 검색해줘"처럼 말하면 화면을 보고 대신 조작해요.</div>' +
        '</div>' +
        permHtml +
        '<div class="plugin-info-box" id="phone-agent-health-box">서버 연결 상태 확인 중...</div>' +
        '<div class="plugin-detail-actions">' +
          (paMissing ? '<button type="button" class="plugin-sub-btn" id="btn-plugin-pa-perms">권한 한 번에 가져오기</button>' : '') +
          '<button type="button" class="plugin-sub-btn" id="btn-plugin-pa-chat">채팅에서 바로 시키기</button>' +
        '</div>' +
        '<div class="plugin-detail-footer"><button type="button" class="plugin-remove-btn" id="btn-plugin-uninstall">플러그인 제거</button></div>';

    }

    bodyEl.innerHTML = '<div class="plugin-detail-card">' +
      '<div class="plugin-detail-head">' +
        '<div class="plugin-icon-badge">' + plugin.icon + '</div>' +
        '<div class="plugin-info">' +
          '<div class="plugin-name">' + esc(plugin.name) + (plugin.experimental ? '<span class="plugin-lab-badge">\uC2E4\uD5D8\uC2E4</span>' : '') + ' 설정</div>' +
          '<div class="plugin-desc">' + esc(plugin.desc) + '</div>' +
        '</div>' +
      '</div>' +
      contentHtml +
    '</div>';

    var uninstallBtn = document.getElementById('btn-plugin-uninstall');
    if (uninstallBtn) {
      uninstallBtn.addEventListener('click', async function () {
        setBusy(uninstallBtn, true, '제거 중');
        try {
          var res = await apiPost('/api/plugins/toggle', { plugin_id: pid, enabled: false });
          state = res.state;
          renderAll();
          viewDetail.classList.add('hidden');
          if (viewPlugins) viewPlugins.classList.remove('hidden');
          renderPluginsView();
          showToast(plugin.name + '을(를) 제거했어요.');
        } catch (err) {
          showToast('제거 실패: ' + err.message);
          setBusy(uninstallBtn, false);
        }
      });
    }

    var campusBtn = document.getElementById('btn-campus-sync');
    if (campusBtn) {
      campusBtn.addEventListener('click', async function () {
        setBusy(campusBtn, true, '동기화 중');
        try {
          var res = await apiPost('/api/plugins/campus/sync', {});
          state = res.state;
          renderAll();
          openPluginSettings(pid);
          showToast('캠퍼스 시간표를 동기화했어요.');
        } catch (err) {
          showToast('동기화 실패: ' + err.message);
          setBusy(campusBtn, false);
        }
      });
    }

    var busRouteBtn = document.getElementById('btn-bus-open-route');
    if (busRouteBtn) {
      busRouteBtn.addEventListener('click', function () {
        switchNav('route');
      });
    }

    var tossBtn = document.getElementById('btn-toss-analyze');
    if (tossBtn) {
      tossBtn.addEventListener('click', async function () {
        var inp = document.getElementById('input-toss-sample');
        var txt = inp ? inp.value.trim() : '';
        if (!txt) return;
        setBusy(tossBtn, true, '분석 중');
        try {
          saveLocalNotification({ room_title: '토스', sender: '토스', text: txt });
          var maskedToss = maskNotificationForAI(txt, '토스', '토스');
          var res = await apiPost('/api/plugins/toss/analyze', { text: maskedToss.masked_text });
          state = res.state;
          openPluginSettings(pid);
          showToast('토스 알림을 분석해 저장했어요.');
        } catch (err) {
          showToast('분석 실패: ' + err.message);
          setBusy(tossBtn, false);
        }
      });
    }

    var tossSettleBtn = document.getElementById('btn-toss-settlement');
    if (tossSettleBtn) {
      tossSettleBtn.addEventListener('click', async function () {
        var ppl = (document.getElementById('select-toss-people')?.value || '2');
        setBusy(tossSettleBtn, true, '계산 중');
        try {
          var res = await apiGet('/api/plugins/toss/settlement?people=' + encodeURIComponent(ppl));
          var box = document.getElementById('toss-settlement-box');
          if (box && res) {
            box.classList.remove('hidden');
            box.innerHTML =
              '<div><strong>' + esc(res.draft || '') + '</strong></div>' +
              '<div style="display:flex;gap:8px;margin-top:8px;">' +
                '<button type="button" class="plugin-sub-btn" id="btn-toss-share" style="flex:1;">카톡 공유</button>' +
                '<button type="button" class="plugin-sub-btn" id="btn-toss-copy" style="flex:1;">문구 복사</button>' +
              '</div>';
            var sb = document.getElementById('btn-toss-share');
            if (sb) sb.addEventListener('click', function () { shareText(res.draft || ''); });
            var cb = document.getElementById('btn-toss-copy');
            if (cb && navigator.clipboard) {
              cb.addEventListener('click', function () {
                navigator.clipboard.writeText(res.draft || '');
                showToast('정산 문구를 복사했어요.');
              });
            }
          }
        } catch (err) {
          showToast('정산 계산 실패: ' + err.message);
        } finally {
          setBusy(tossSettleBtn, false);
        }
      });
    }

    var voiceEnrollInp = document.getElementById('input-voice-enroll');
    if (voiceEnrollInp) {
      voiceEnrollInp.addEventListener('change', async function () {
        var vf = voiceEnrollInp.files && voiceEnrollInp.files[0];
        if (!vf) return;
        var vfd = new FormData();
        vfd.append('file', vf);
        showToast('내 목소리 임베딩 등록 중...');
        try {
          var vr = await fetch('/api/voice/enroll', { method: 'POST', body: vfd });
          var vd = await vr.json();
          if (vd && vd.state) {
            state = vd.state;
            renderAll();
            openPluginSettings('call-recorder');
          }
          showToast('내 목소리 등록 완료! 이제 화자 분리가 더 정확해져요.');
        } catch (err) {
          showToast('목소리 등록 실패: ' + err.message);
        }
      });
    }

    var callAudioInp = document.getElementById('input-call-audio');
    if (callAudioInp) {
      callAudioInp.addEventListener('change', async function () {
        var f = callAudioInp.files && callAudioInp.files[0];
        if (!f) return;
        var caller = (document.getElementById('input-call-caller')?.value || '통화 상대').trim();
        var fd = new FormData();
        fd.append('file', f);
        fd.append('caller', caller);
        showToast('통화 녹음 필사 중...');
        try {
          var r = await fetch('/api/plugins/call/upload', { method: 'POST', headers: getAuthHeaders(), body: fd });
          var data = await waitForCallUpload(await r.json());
          if (data && data.state) {
            state = data.state;
            renderAll();
            openPluginSettings(pid);
            showToast('필사 완료! 일정·대화에 반영했어요.');
          } else if (data && data.detail) {
            showToast('필사 실패: ' + data.detail);
          }
        } catch (err) {
          showToast('필사 실패: ' + err.message);
        }
      });
    }

    var recBtn = document.getElementById('btn-call-record-toggle');
    if (recBtn) {
      var mediaRec = null;
      var recChunks = [];
      recBtn.addEventListener('click', async function () {
        if (mediaRec && mediaRec.state === 'recording') {
          mediaRec.stop();
          recBtn.textContent = '필사 중...';
          return;
        }
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
          showToast('이 브라우저에서는 마이크 녹음을 지원하지 않아 파일 업로드를 이용해주세요.');
          return;
        }
        try {
          var stream = await navigator.mediaDevices.getUserMedia({ audio: true });
          recChunks = [];
          mediaRec = new MediaRecorder(stream);
          mediaRec.ondataavailable = function (ev) { if (ev.data && ev.data.size > 0) recChunks.push(ev.data); };
          mediaRec.onstop = async function () {
            stream.getTracks().forEach(function (t) { t.stop(); });
            var blob = new Blob(recChunks, { type: 'audio/webm' });
            var caller = (document.getElementById('input-call-caller')?.value || '통화 상대').trim();
            var fd = new FormData();
            fd.append('file', blob, 'live_call.webm');
            fd.append('caller', caller);
            try {
              var r = await fetch('/api/plugins/call/upload', { method: 'POST', headers: getAuthHeaders(), body: fd });
              var data = await waitForCallUpload(await r.json());
              if (data && data.state) {
                state = data.state;
                renderAll();
                openPluginSettings(pid);
                showToast('통화 녹음 필사 및 일정 반영 완료!');
              } else if (data && data.detail) {
                showToast('필사 오류: ' + data.detail);
              }
            } catch (err) {
              showToast('필사 오류: ' + err.message);
            }
          };
          mediaRec.start();
          recBtn.textContent = '녹음 중지 · 필사';
        } catch (err) {
          showToast('마이크 권한이 필요해요: ' + err.message);
        }
      });
    }

    var autoCallBtn = document.getElementById('btn-call-auto-toggle');
    if (autoCallBtn && window.PulseNative && typeof window.PulseNative.setAutoCallEnabled === 'function') {
      autoCallBtn.addEventListener('click', function () {
        try {
          var cur = JSON.parse(window.PulseNative.getCallRecordConfig() || '{}');
          window.PulseNative.setAutoCallEnabled(!cur.enabled);
        } catch (_e) {}
      });
    }
    var grantCallBtn = document.getElementById('btn-call-grant-perms');
    if (grantCallBtn && window.PulseNative && typeof window.PulseNative.requestCallPermissions === 'function') {
      grantCallBtn.addEventListener('click', function () {
        window.PulseNative.requestCallPermissions();
      });
    }
    var scanLatestBtn = document.getElementById('btn-call-scan-latest');
    if (scanLatestBtn && window.PulseNative && typeof window.PulseNative.scanLatestSystemCallRecording === 'function') {
      scanLatestBtn.addEventListener('click', function () {
        window.PulseNative.scanLatestSystemCallRecording();
      });
    }
    var modeSel = document.getElementById('select-call-auto-mode');
    if (modeSel && window.PulseNative && typeof window.PulseNative.setAutoCallMode === 'function') {
      modeSel.addEventListener('change', function () {
        window.PulseNative.setAutoCallMode(modeSel.value);
      });
    }
    if (pid === 'call-recorder') {
      window.PulseCallConfigRefresh = function () {
        if (!viewDetail.classList.contains('hidden')) openPluginSettings('call-recorder');
      };
    }

    if (pid === 'phone-agent') {
      var paBox = document.getElementById('phone-agent-health-box');
      var loadPaHealth = async function () {
        if (!paBox) return;
        try {
          var hr = await apiGet('/api/phone/agent/health');
          paBox.innerHTML = hr && (hr.configured || hr.ready)
            ? '● 하루 화면 비서 연결 정상'
            : '연결 대기 중 (' + esc((hr && (hr.error || hr.reason)) || '서버 확인 필요') + ')';
        } catch (_e) {
          paBox.textContent = '서버 상태를 확인할 수 없어요.';
        }
      };
      loadPaHealth();
      var paPermBtn = document.getElementById('btn-plugin-pa-perms');
      if (paPermBtn) {
        paPermBtn.addEventListener('click', function () {
          if (window.PulseNative && typeof window.PulseNative.requestPhoneAgentPermissions === 'function') {
            window.PulseNative.requestPhoneAgentPermissions();
            setTimeout(function () { openPluginSettings('phone-agent'); }, 1000);
          }
        });
      }
      var paChatBtn = document.getElementById('btn-plugin-pa-chat');
      if (paChatBtn) {
        paChatBtn.addEventListener('click', function () {
          closePluginsModal();
          if (typeof openChatSheet === 'function') openChatSheet();
          var ci = document.getElementById('chat-input');
          if (ci) {
            ci.placeholder = '예: 크롬 열어서 천안 날씨 검색해줘';
            ci.focus();
          }
        });
      }
    }

    if (pid === 'parcel-tracker') {
      var loadParcels = async function () {
        try {
          var pr = await apiGet('/api/plugins/parcel/list');
          var pbox = document.getElementById('parcel-list-box');
          if (!pbox) return;
          var list = (pr && pr.parcels) || [];
          pbox.innerHTML = list.length
            ? list.slice(0, 6).map(function (p) {
                return '<div class="plugin-toss-row"><span>' + esc(p.carrier) + ' · ' + esc(p.tracking_no) + '</span><strong>' + esc(p.status) + '</strong></div>';
              }).join('')
            : '<div class="plugin-status-txt">등록된 운송장이 없어요.</div>';
        } catch (_e) {}
      };
      loadParcels();
      var pAddBtn = document.getElementById('btn-parcel-add');
      if (pAddBtn) {
        pAddBtn.addEventListener('click', async function () {
          var no = (document.getElementById('input-parcel-no')?.value || '').trim();
          if (!no) return showToast('운송장 번호를 입력해 주세요.');
          setBusy(pAddBtn, true, '등록 중');
          try {
            await apiPost('/api/plugins/parcel/add', { tracking_no: no, carrier: 'CJ대한통운' });
            document.getElementById('input-parcel-no').value = '';
            await loadParcels();
            showToast('택배 추적을 등록했어요.');
          } catch (err) {
            showToast('등록 실패: ' + err.message);
          } finally {
            setBusy(pAddBtn, false);
          }
        });
      }
    }

    if (pid === 'weather-outfit') {
      var loadWeather = async function () {
        try {
          var wr = await apiGet('/api/plugins/weather');
          var wbox = document.getElementById('weather-status-box');
          if (wbox && wr) {
            var tempTxt = wr.temp_c !== null && wr.temp_c !== undefined ? (wr.temp_c + '°C') : '--°C';
            var rainTxt = '강수 ' + esc(String(wr.max_rain_prob || 0)) + '% · ' + (wr.umbrella ? '☔ 우산 필요' : '☀️ 우산 불필요');
            wbox.innerHTML = '<div class="plugin-weather-loc">' + esc(wr.label || '현재 위치') + '</div>' +
              '<div class="plugin-weather-main">' +
                '<div class="plugin-weather-temp">' + esc(tempTxt) + '</div>' +
                '<div class="plugin-weather-pill">' + rainTxt + '</div>' +
              '</div>' +
              '<div class="plugin-weather-tip">' + esc(wr.tip || '') + '</div>';
          }
        } catch (_e) {}
      };
      loadWeather();
      var wBtn = document.getElementById('btn-weather-refresh');
      if (wBtn) wBtn.addEventListener('click', loadWeather);
    }

    if (pid === 'morning-briefing') {
      var bBtn = document.getElementById('btn-briefing-now');
      if (bBtn) {
        bBtn.addEventListener('click', async function () {
          setBusy(bBtn, true, '생성 중');
          try {
            var br = await apiPost('/api/background/tick', {});
            if (br && br.state) {
              state = br.state;
              renderAll();
            }
            showToast('하루 채팅창에 브리핑을 업데이트했어요.');
            openChatSheet(true);
          } finally {
            setBusy(bBtn, false);
          }
        });
      }
    }

    if (pid === 'late-shield') {
      var lBtn = document.getElementById('btn-late-shield-run');
      if (lBtn) {
        lBtn.addEventListener('click', async function () {
          setBusy(lBtn, true, '계산 중');
          try {
            var lr = await apiPost('/api/schedule/late-rescue', {});
            if (lr && lr.state) {
              state = lr.state;
              renderAll();
            }
            openChatSheet(true);
          } finally {
            setBusy(lBtn, false);
          }
        });
      }
    }

    if (pid === 'meeting-links') {
      var sBtn = document.getElementById('btn-link-summarize');
      if (sBtn) {
        sBtn.addEventListener('click', async function () {
          var urlVal = (document.getElementById('input-link-url')?.value || '').trim();
          if (!urlVal) return showToast('URL을 입력해 주세요.');
          setBusy(sBtn, true, '요약 중');
          try {
            var sr = await apiPost('/api/web/summarize', { url: urlVal });
            var sbox = document.getElementById('link-summary-box');
            if (sbox && sr) {
              sbox.classList.remove('hidden');
              sbox.innerHTML = '<div class="plugin-summary-title">' + esc(sr.title || '링크 요약') + '</div>' +
                '<div class="plugin-summary-body">' + esc(sr.summary || '') + '</div>';
            }
          } catch (err) {
            showToast('요약 실패: ' + err.message);
          } finally {
            setBusy(sBtn, false);
          }
        });
      }
    }

    if (pid === 'google-calendar') {
      var gBtn = document.getElementById('btn-gcal-sync');
      if (gBtn) {
        gBtn.addEventListener('click', async function () {
          var ics = (document.getElementById('input-gcal-ics')?.value || '').trim();
          setBusy(gBtn, true, '동기화 중');
          try {
            var gr = await apiPost('/api/plugins/gcal/sync', { ics_url: ics });
            if (gr && gr.state) {
              state = gr.state;
              renderAll();
            }
            var gbox = document.getElementById('gcal-status-box');
            if (gbox) {
              if (gr && gr.created != null) {
                gbox.textContent = '구글 캘린더 동기화 완료 (생성 ' + (gr.created || 0) + ' · 수정 ' + (gr.updated || 0) + ' · 삭제 ' + (gr.deleted || 0) + ' · 건너뜀 ' + (gr.skipped || 0) + ')';
              } else {
                gbox.textContent = '구글 캘린더 일정 ' + (gr.synced_count || 0) + '건을 동기화했어요.';
              }
            }
            showToast('구글 캘린더 동기화 완료!');
          } catch (err) {
            showToast('동기화 실패: ' + err.message);
          } finally {
            setBusy(gBtn, false);
          }
        });
      }
    }

    if (pid === 'notion-sync') {
      var nBtn = document.getElementById('btn-notion-sync');
      if (nBtn) {
        nBtn.addEventListener('click', async function () {
          var tok = (document.getElementById('input-notion-token')?.value || '').trim();
          var dbid = (document.getElementById('input-notion-db')?.value || '').trim();
          setBusy(nBtn, true, '연동 중');
          try {
            var nr = await apiPost('/api/plugins/notion/sync', { token: tok, database_id: dbid });
            var nbox = document.getElementById('notion-pages-box');
            if (nbox && nr) {
              var pages = nr.pages || [];
              nbox.innerHTML = pages.length
                ? pages.map(function (pg) {
                    return '<div class="plugin-toss-row"><span>' + esc(pg.title) + '</span><strong>Notion</strong></div>';
                  }).join('')
                : '<div class="plugin-status-txt">불러온 페이지가 없어요.</div>';
            }
            showToast('Notion DB 항목 ' + (nr.count || 0) + '건을 불러왔어요.');
          } catch (err) {
            showToast('Notion 오류: ' + err.message);
          } finally {
            setBusy(nBtn, false);
          }
        });
      }
    }
  }

  function setSheetOpen(backdropId, open) {
    var backdrop = document.getElementById(backdropId);
    if (!backdrop) return;
    var sheet = backdrop.querySelector('.bottom-sheet');
    if (open) {
      backdrop.classList.remove('hidden');
      if (sheet) sheet.style.transform = '';
      requestAnimationFrame(function () {
        backdrop.classList.add('is-open');
      });
    } else {
      backdrop.classList.remove('is-open');
      setTimeout(function () {
        if (!backdrop.classList.contains('is-open')) {
          backdrop.classList.add('hidden');
          if (sheet) sheet.style.transform = '';
        }
      }, 520);
    }
  }

  function flyOrbTo(targetParent, isOpening) {
    var stage = document.getElementById('orb-stage');
    if (!stage || !targetParent || stage.parentElement === targetParent) return;
    var first = stage.getBoundingClientRect();
    stage.dataset.orbFlipping = '1';
    stage.style.transition = 'none';
    stage.style.transform = '';
    targetParent.appendChild(stage);
    var last = stage.getBoundingClientRect();

    var dx = (first.left + first.width * 0.5) - (last.left + last.width * 0.5);
    var dy = (first.top + first.height * 0.5) - (last.top + last.height * 0.5);
    var s = first.width && last.width ? (first.width / last.width) : 1;
    var spinDeg = isOpening ? -240 : 240;

    stage.style.transform = 'translate3d(' + dx.toFixed(1) + 'px,' + dy.toFixed(1) + 'px,0) scale(' + s.toFixed(3) + ') rotate(' + spinDeg + 'deg)';
    if (window.PulseOrb && window.PulseOrb.triggerVortex) {
      window.PulseOrb.triggerVortex(isOpening ? 1.15 : 0.8);
    }
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        stage.style.transition = 'transform 0.48s cubic-bezier(0.28, 1.14, 0.42, 1)';
        stage.style.transform = 'translate3d(0,0,0) scale(1) rotate(0deg)';
        setTimeout(function () {
          stage.style.transition = '';
          stage.style.transform = '';
          delete stage.dataset.orbFlipping;
          if (window.PulseOrb && window.PulseOrb.triggerReaction) {
            window.PulseOrb.triggerReaction('done');
          }
        }, 500);
      });
    });
  }

  function openChatSheet(open) {
    setSheetOpen('chat-sheet-backdrop', open);
    var dock = document.getElementById('chat-orb-dock');
    var fab = document.getElementById('btn-orb-chat');
    if (open) {
      updateOrbBadge(0);
      pushGeolocation();
      flyOrbTo(dock, true);
      setTimeout(function () {
        var ci = document.getElementById('chat-input');
        if (ci && ci.getAttribute('data-input-mode') === 'number' && window.PulseChat && typeof window.PulseChat.focusNumericInput === 'function') {
          window.PulseChat.focusNumericInput();
        }
      }, 140);
    } else {
      flyOrbTo(fab, false);
    }
  }

  function openDemoSheet(open) {
    setSheetOpen('demo-sheet-backdrop', open);
  }

  function toHHMM(iso) {
    return String(iso || '').slice(11, 16);
  }

  function addMinutesToHHMM(value, minutes) {
    var parts = String(value || '09:00').split(':');
    var total = parseInt(parts[0], 10) * 60 + parseInt(parts[1], 10) + minutes;
    total = Math.max(0, Math.min(23 * 60 + 59, total));
    return pad2(Math.floor(total / 60)) + ':' + pad2(total % 60);
  }

  function hideLocationResults() {
    var results = document.getElementById('schedule-location-results');
    if (results) {
      results.classList.add('hidden');
      results.innerHTML = '';
    }
  }

  function showLocationResultsMessage(message) {
    var results = document.getElementById('schedule-location-results');
    if (!results) return;
    results.innerHTML = '<div class="location-result-empty">' + esc(message) + '</div>';
    results.classList.remove('hidden');
  }

  function renderLocationResults(places) {
    var results = document.getElementById('schedule-location-results');
    if (!results) return;
    results.innerHTML = '';
    if (!places || !places.length) {
      showLocationResultsMessage('네이버 지도에서 실제 장소를 찾지 못했어요. 다른 이름으로 검색해 보세요.');
      return;
    }
    places.forEach(function (place) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'location-result-item';
      var metaBits = [];
      if (place.category) metaBits.push(place.category);
      if (place.address) metaBits.push(place.address);
      btn.innerHTML =
        '<span class="location-result-name">' + esc(place.name) + '</span>' +
        '<span class="location-result-addr">' + esc(metaBits.join(' · ')) + '</span>';
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        var input = document.getElementById('schedule-location');
        if (input) input.value = place.name;
        editingLatLng = { lat: Number(place.lat), lng: Number(place.lng) };
        editingPlaceSelected = place.name;
        hideLocationResults();
      });
      results.appendChild(btn);
    });
    results.classList.remove('hidden');
  }

  function searchLocations(query) {
    clearTimeout(locationSearchTimer);
    if (!query || query.trim().length < 2) {
      hideLocationResults();
      return;
    }
    locationSearchTimer = setTimeout(async function () {
      try {
        var res = await apiGet('/api/places?q=' + encodeURIComponent(query.trim()));
        renderLocationResults(res.places || []);
      } catch (_e) {
        showLocationResultsMessage('네이버 지도 검색에 실패했어요. 잠시 후 다시 시도해 주세요.');
      }
    }, 220);
  }

  function openScheduleEditor(block, date) {
    editingBlockId = block ? block.id : null;
    editingLatLng = block && block.lat != null && block.lng != null ? { lat: block.lat, lng: block.lng } : null;
    editingOriginalLocation = block ? String(block.location_name || '') : '';
    editingPlaceSelected = block ? String(block.location_name || '') : null;

    var titleEl = document.getElementById('schedule-sheet-title');
    var deleteBtn = document.getElementById('btn-delete-schedule');
    var titleInput = document.getElementById('schedule-title');
    var dateInput = document.getElementById('schedule-date');
    var startInput = document.getElementById('schedule-start');
    var endInput = document.getElementById('schedule-end');
    var locInput = document.getElementById('schedule-location');
    var flexInput = document.getElementById('schedule-flexibility');
    var roomInput = document.getElementById('schedule-room');

    var day = (block && block.date) || date || selectedDate || TODAY;
    var start = block ? toHHMM(block.start_time) : '18:00';
    var end = block ? toHHMM(block.end_time) : addMinutesToHHMM(start, 90);

    if (titleEl) titleEl.textContent = block ? '일정 수정' : '일정 추가';
    if (deleteBtn) deleteBtn.classList.toggle('hidden', !block);
    if (titleInput) titleInput.value = block ? block.title : '';
    if (dateInput) dateInput.value = day;
    if (startInput) startInput.value = start;
    if (endInput) endInput.value = end;
    if (locInput) locInput.value = block ? block.location_name : '';
    if (flexInput) flexInput.value = block && block.flexibility === 'SOFT' ? 'SOFT' : 'HARD';
    var flexValue = flexInput ? flexInput.value : 'HARD';
    document.querySelectorAll('[data-schedule-flex]').forEach(function (b) {
      b.classList.toggle('is-active', b.getAttribute('data-schedule-flex') === flexValue);
    });
    if (roomInput) roomInput.value = block ? (block.related_room || '') : '';
    hideLocationResults();
    setSheetOpen('schedule-sheet-backdrop', true);
    if (titleInput) setTimeout(function () { titleInput.focus(); }, 120);
  }

  async function saveScheduleFromForm(e) {
    e.preventDefault();
    var title = document.getElementById('schedule-title').value.trim();
    var date = document.getElementById('schedule-date').value;
    var start = document.getElementById('schedule-start').value;
    var end = document.getElementById('schedule-end').value;
    var loc = document.getElementById('schedule-location').value.trim();
    var flex = document.getElementById('schedule-flexibility').value;
    var room = document.getElementById('schedule-room').value.trim();
    if (!title || !date || !start || !end || !loc) return;
    if (end <= start) {
      showToast('종료 시간은 시작 시간보다 늦어야 합니다.');
      return;
    }
    var locationChanged = !editingBlockId || loc !== editingOriginalLocation;
    if (locationChanged && (!editingPlaceSelected || editingPlaceSelected !== loc || !editingLatLng)) {
      showToast('네이버 지도에서 실제 장소를 검색해 선택해 주세요.');
      searchLocations(loc);
      return;
    }

    var payload = {
      title: title,
      date: date,
      start_time: start,
      end_time: end,
      location_name: loc,
      flexibility: flex,
      related_room: room
    };
    if (editingLatLng && editingLatLng.lat != null && editingLatLng.lng != null) {
      payload.lat = Number(editingLatLng.lat);
      payload.lng = Number(editingLatLng.lng);
    }

    var btn = document.getElementById('btn-save-schedule');
    setBusy(btn, true, '저장 중...');
    try {
      var res = editingBlockId
        ? await apiPatch('/api/schedule/' + encodeURIComponent(editingBlockId), payload)
        : await apiPost('/api/schedule', payload);
      state = res.state;
      timelineMode = 'current';
      setSheetOpen('schedule-sheet-backdrop', false);
      selectDay(date);
      renderAll();
      showToast(editingBlockId ? '일정을 수정했습니다.' : '일정을 추가했습니다.');
      loadCurrentRoute(true);
    } catch (err) {
      showToast('일정 저장 실패: ' + err.message);
    } finally {
      setBusy(btn, false);
    }
  }

  async function deleteSchedule() {
    if (!editingBlockId) return;
    if (!window.confirm('이 일정을 삭제할까요?')) return;
    var btn = document.getElementById('btn-delete-schedule');
    setBusy(btn, true, '삭제 중');
    try {
      var res = await apiDelete('/api/schedule/' + encodeURIComponent(editingBlockId));
      state = res.state;
      timelineMode = 'current';
      setSheetOpen('schedule-sheet-backdrop', false);
      renderAll();
      showToast('일정을 삭제했습니다.');
      loadCurrentRoute(true);
    } catch (err) {
      showToast('일정 삭제 실패: ' + err.message);
    } finally {
      setBusy(btn, false);
    }
  }

  async function loadCurrentRoute(silent) {
    if (!state) return;
    try {
      var blocks = Array.isArray(state.schedule_blocks) ? state.schedule_blocks : [];
      var nowText = String(state.now || '').slice(0, 16);
      var todayText = String(state.today || '');
      var hasUpcoming = blocks.some(function (b) {
        if (!b || b.flexibility === 'TRAVEL' || b.status === 'COMPLETED') return false;
        if (todayText && b.date && b.date !== todayText) return false;
        if (nowText && b.start_time && String(b.start_time).slice(0, 16) < nowText) return false;
        return true;
      });
      if (!hasUpcoming) {
        currentRouteInfo = null;
        if (window.PulseMap && window.PulseMap.renderRoute) {
          window.PulseMap.renderRoute(null, blocks, state);
        }
        return;
      }
      var res = await apiGet('/api/route?origin=current');
      if (res && res.route) {
        currentRouteInfo = res.route;
        if (window.PulseMap) {
          window.PulseMap.renderRoute(res.route, blocks, state);
        }
      }
    } catch (e) {
      if (!silent) showToast('경로 계산 실패: ' + e.message);
    }
  }

  function pushGeolocation(interactive) {
    if (window.PulseNative && typeof window.PulseNative.requestLocation === 'function') {
      try { window.PulseNative.requestLocation(); } catch (_e) {}
    }
    if (!navigator.geolocation) return;
    navigator.geolocation.getCurrentPosition(function (pos) {
      apiPost('/api/location', {
        lat: pos.coords.latitude,
        lng: pos.coords.longitude,
        accuracy: pos.coords.accuracy,
        label: '현재 위치'
       }).then(function (res) {
         if (res && res.state) state = res.state;
         renderAll();
         renderUserSheet();
         loadCurrentRoute(true);
         if (interactive && res && res.user_location) {
           showToast('현재 위치: ' + (res.user_location.label || '갱신 완료'));
         }
         if (!geoPollTimer) {
           geoPollTimer = setInterval(function () { pushGeolocation(false); }, 60000);
         }
       }).catch(function () {});
    }, function (err) {
      if (interactive && err && err.code === 1) {
        showToast('브라우저/기기 설정에서 위치 권한을 허용해 주세요.');
      }
    }, { enableHighAccuracy: false, timeout: 10000, maximumAge: 10000 });
  }

  function closeEventStream() {
    if (eventStreamRetryTimer) {
      clearTimeout(eventStreamRetryTimer);
      eventStreamRetryTimer = null;
    }
    if (eventStreamAbort) {
      try { eventStreamAbort.abort(); } catch (_e) {}
      eventStreamAbort = null;
    }
  }

  function handleSseBlock(block) {
    if (!block || block.charAt(0) === ':') return;
    var eventName = 'message';
    var dataLines = [];
    block.split(/\r?\n/).forEach(function (line) {
      if (!line || line.charAt(0) === ':') return;
      if (line.indexOf('event:') === 0) {
        eventName = line.slice(6).trim();
      } else if (line.indexOf('data:') === 0) {
        dataLines.push(line.slice(5).trim());
      }
    });
    if (!dataLines.length) return;
    try {
      var payload = JSON.parse(dataLines.join('\n'));
      if (eventName === 'state' && payload && payload.state) {
        applyStateSnapshot(payload.state, payload.reason);
        refreshAdherence();
      }
    } catch (_err) {}
  }

  function scheduleEventReconnect() {
    if (eventStreamRetryTimer || document.hidden || eventStreamAuthBlocked) return;
    var delay = eventStreamRetryMs;
    eventStreamRetryMs = Math.min(30000, Math.round(eventStreamRetryMs * 1.8));
    eventStreamRetryTimer = setTimeout(function () {
      eventStreamRetryTimer = null;
      connectEventStream();
    }, delay);
  }

  function connectEventStream() {
    if (eventStreamAbort || document.hidden || eventStreamAuthBlocked) return;
    if (eventStreamRetryTimer) {
      clearTimeout(eventStreamRetryTimer);
      eventStreamRetryTimer = null;
    }
    var controller = new AbortController();
    eventStreamAbort = controller;
    fetch('/api/events', {
      method: 'GET',
      headers: getAuthHeaders({ 'Accept': 'text/event-stream' }),
      cache: 'no-store',
      signal: controller.signal
    }).then(function (res) {
      if (res.status === 401) {
        eventStreamAuthBlocked = true;
        throw new Error('auth required');
      }
      if (!res.ok || !res.body || !res.body.getReader) {
        throw new Error('SSE HTTP ' + res.status);
      }
      eventStreamRetryMs = 1000;
      var reader = res.body.getReader();
      var decoder = new TextDecoder('utf-8');
      var buffer = '';
      function pump() {
        return reader.read().then(function (chunk) {
          if (chunk.done) throw new Error('SSE closed');
          buffer += decoder.decode(chunk.value, { stream: true });
          var boundary = buffer.indexOf('\n\n');
          while (boundary !== -1) {
            var block = buffer.slice(0, boundary).replace(/\r/g, '');
            buffer = buffer.slice(boundary + 2);
            handleSseBlock(block);
            boundary = buffer.indexOf('\n\n');
          }
          return pump();
        });
      }
      return pump();
    }).catch(function (err) {
      if (controller.signal.aborted) return;
      if (err && err.message === 'auth required') return;
    }).finally(function () {
      if (eventStreamAbort === controller) {
        eventStreamAbort = null;
        scheduleEventReconnect();
      }
    });
  }

  function reconnectEventStream() {
    closeEventStream();
    eventStreamAuthBlocked = false;
    eventStreamRetryMs = 1000;
    connectEventStream();
    if (typeof refreshState === 'function') refreshState(true);
  }

  function bindSheetDrag(backdropId, closeFn) {
    var backdrop = document.getElementById(backdropId);
    if (!backdrop) return;
    var sheet = backdrop.querySelector('.bottom-sheet');
    var handle = backdrop.querySelector('.sheet-handle-bar');
    if (!sheet || !handle) return;
    var startY = 0;
    var deltaY = 0;
    var dragging = false;

    handle.addEventListener('pointerdown', function (e) {
      dragging = true;
      startY = e.clientY;
      deltaY = 0;
      sheet.classList.add('is-dragging');
      if (handle.setPointerCapture) handle.setPointerCapture(e.pointerId);
    });
    handle.addEventListener('pointermove', function (e) {
      if (!dragging) return;
      deltaY = Math.max(0, e.clientY - startY);
      sheet.style.transform = 'translateY(' + deltaY + 'px)';
    });
    function finishDrag() {
      if (!dragging) return;
      dragging = false;
      sheet.classList.remove('is-dragging');
      if (deltaY > 90) {
        closeFn();
      } else {
        sheet.style.transform = '';
      }
    }
    handle.addEventListener('pointerup', finishDrag);
    handle.addEventListener('pointercancel', finishDrag);
  }

  async function selectProfile(profileId) {
    try {
      await apiPost('/api/profile/select', { profile_id: profileId });
      state = await apiGet('/api/state');
      renderAll();
      showToast('프로필이 전환되었습니다.');
    } catch (e) {
      showToast('프로필 전환 실패: ' + e.message);
    }
  }

  async function runScenario(scenarioId) {
    var btn = document.querySelector('[data-scenario-id="' + scenarioId + '"] .top-chip-btn');
    setBusy(btn, true, '실행 중');
    if (window.PulseOrb) window.PulseOrb.setOrbState('THINKING', '시나리오 분석 중');
    try {
      var res = await apiPost('/api/scenarios/' + encodeURIComponent(scenarioId) + '/run', {});
      state = res.state;
      if (res.decision && res.decision.decision_type === 'ACTION_PROPOSED') {
        timelineMode = 'diff';
      }
      TODAY = state.today || TODAY;
      selectDay(TODAY);
      renderAll();
      refreshAdherence();
      openDemoSheet(false);
      switchNav('schedule');
      var dtype = res.decision && res.decision.decision_type;
      var toastMap = {
        ACTION_PROPOSED: '일정 변경안이 도착했습니다.',
        NO_CHANGE: '기존 일정과 동일해 변경하지 않았습니다.',
        HOLD: '정보가 부족해 확인 질문만 준비했습니다.'
      };
      if (dtype !== 'SILENT') {
        showToast(toastMap[dtype] || '시나리오를 반영했습니다.');
      }
    } catch (e) {
      showToast('시나리오 실행 실패: ' + e.message);
      syncOrbFromState();
    } finally {
      setBusy(btn, false);
    }
  }

  async function approveDecision(decisionId) {
    var btn = document.getElementById('btn-dock-approve');
    setBusy(btn, true, '반영 중...');
    try {
      var res = await apiPost('/api/decisions/' + encodeURIComponent(decisionId) + '/approve', {});
      state = res.state;
      timelineMode = 'current';
      var rejRow = document.getElementById('dock-reject-row');
      if (rejRow) {
        rejRow.classList.remove('is-open');
        rejRow.setAttribute('aria-hidden', 'true');
      }
      renderAll();
      refreshAdherence();
      playTimelineCommit('approve');
      showToast('시간표 변경을 반영했습니다.');
    } catch (e) {
      showToast('반영 실패: ' + e.message);
    } finally {
      setBusy(btn, false);
    }
  }

  async function rejectDecision(decisionId, reason) {
    var btn = document.getElementById('btn-dock-reject-confirm');
    setBusy(btn, true, '처리 중');
    try {
      var res = await apiPost('/api/decisions/' + encodeURIComponent(decisionId) + '/reject', {
        reason: reason || '사용자 거절'
      });
      state = res.state;
      timelineMode = 'current';
      var rejRow = document.getElementById('dock-reject-row');
      var rejInput = document.getElementById('dock-reject-input');
      if (rejRow) {
        rejRow.classList.remove('is-open');
        rejRow.setAttribute('aria-hidden', 'true');
      }
      if (rejInput) rejInput.value = '';
      renderAll();
      refreshAdherence();
      playTimelineCommit('reject');
      showToast('기존 일정을 유지했습니다.');
    } catch (e) {
      showToast('거절 처리 실패: ' + e.message);
    } finally {
      setBusy(btn, false);
    }
  }

  async function loadInitialState() {
    var results = await Promise.all([apiGet('/api/state'), apiGet('/api/scenarios'), fetchAdherenceSafe(), fetchHabitsSafe()]);
    state = results[0];
    scenarios = results[1].scenarios || [];
    adherenceItems = results[2] || [];
    habitsData = results[3] || { patterns: [], insights: [] };
    habitsSignature = habitsSignatureOf(habitsData);
    preloadNaverMapsSdk();
    if (state.today) TODAY = state.today;
    selectedDate = TODAY;
    viewYear = parseInt(TODAY.slice(0, 4), 10);
    viewMonth = parseInt(TODAY.slice(5, 7), 10);
    renderScenarios();
    selectDay(TODAY);
    renderAll();
    loadCurrentRoute(true);
    connectEventStream();
    pushGeolocation(false);
  }

  async function init() {
    if (window.PulseOrb) {
      window.PulseOrb.init(document.getElementById('orb-stage'));
    }
    if (window.PulseChat) {
      window.PulseChat.init({
        onApprove: approveDecision,
        onReject: rejectDecision,
        onUndo: async function (decisionId) {
          try {
            var res = await apiPost('/api/decisions/' + encodeURIComponent(decisionId) + '/undo', {});
            if (res && res.state) {
              state = res.state;
              renderAll();
              showToast('방금 변경을 이전 시간표로 되돌렸어요.');
            }
          } catch (err) {
            showToast('되돌리기 실패: ' + err.message);
          }
        },
        onToast: showToast,
        onShare: shareText,
        onEditBlock: function (blk) {
          openChatSheet(false);
          openScheduleEditor(blk, (blk && blk.date) || selectedDate);
        },
        onViewMap: function (loc) {
          openInNaverMap(loc);
        },
        onStreamDone: function (newState, newDecision) {
          if (newState) {
            state = newState;
            if (newDecision && newDecision.decision_type === 'ACTION_PROPOSED') {
              timelineMode = 'diff';
            }
            renderAll();
            refreshAdherence();
          }
        }
      });
    }

    document.querySelectorAll('.nav-tab').forEach(function (btn) {
      btn.addEventListener('click', function () {
        switchNav(btn.getAttribute('data-nav'));
      });
    });

    var adherenceCloseBtn = document.getElementById('btn-adherence-banner-close');
    if (adherenceCloseBtn) {
      adherenceCloseBtn.addEventListener('click', function () {
        var item = getPrimaryAdherenceItem();
        if (item) adherenceBannerDismissedKey = adherenceBannerKey(item);
        renderAdherenceBanner();
      });
    }

    var timelineEl = document.getElementById('timeline-container');
    if (timelineEl) {
      timelineEl.addEventListener('scroll', syncTimelineFade);
      var tlTouchX = 0;
      var tlTouchY = 0;
      timelineEl.addEventListener('touchstart', function (e) {
        if (e.touches && e.touches[0]) {
          tlTouchX = e.touches[0].clientX;
          tlTouchY = e.touches[0].clientY;
        }
      }, { passive: true });
      timelineEl.addEventListener('touchend', function (e) {
        if (!e.changedTouches || !e.changedTouches[0]) return;
        var dx = e.changedTouches[0].clientX - tlTouchX;
        var dy = e.changedTouches[0].clientY - tlTouchY;
        if (Math.abs(dx) > 54 && Math.abs(dx) > Math.abs(dy) * 1.4) {
          var cur = new Date(selectedDate + 'T00:00:00');
          var step = dx < 0 ? 1 : -1;
          var nextDt = new Date(cur.getTime() + step * 86400000);
          selectDay(localDateStr(nextDt));
        }
      }, { passive: true });
    }

    renderWeekStrip();

    var heroWheelBtn = document.getElementById('btn-hero-day-wheel');
    if (heroWheelBtn) {
      var holdTimer = null;
      var holdingWheel = false;
      var holdStartY = 0;
      var holdBaseScroll = 0;

      function startHoldWheel() {
        if (holdingWheel) return;
        holdingWheel = true;
        toggleDayWheel(true);
        var sc = document.getElementById('day-wheel-scroll');
        holdBaseScroll = sc ? sc.scrollTop : 0;
      }

      heroWheelBtn.addEventListener('pointerdown', function (e) {
        e.preventDefault();
        holdStartY = e.clientY;
        holdingWheel = false;
        if (heroWheelBtn.setPointerCapture) {
          try { heroWheelBtn.setPointerCapture(e.pointerId); } catch (_e) {}
        }
        if (holdTimer) clearTimeout(holdTimer);
        holdTimer = setTimeout(startHoldWheel, 150);
      });

      heroWheelBtn.addEventListener('pointermove', function (e) {
        var dy = e.clientY - holdStartY;
        if (!holdingWheel && Math.abs(dy) >= 6) {
          if (holdTimer) { clearTimeout(holdTimer); holdTimer = null; }
          startHoldWheel();
        }
        if (!holdingWheel) return;
        var sc = document.getElementById('day-wheel-scroll');
        if (!sc) return;
        // Dragging down moves earlier, dragging up moves later (natural wheel scrub)
        sc.scrollTop = Math.max(0, Math.min(sc.scrollHeight - sc.clientHeight, holdBaseScroll - dy * 1.15));

        var centerY = sc.scrollTop + 38 + 19;
        var items = sc.querySelectorAll('.day-wheel-item');
        var closest = null;
        var minDist = 9999;
        items.forEach(function (it) {
          var mid = it.offsetTop + 19;
          var dist = Math.abs(mid - centerY);
          if (dist < minDist) {
            minDist = dist;
            closest = it;
          }
        });
        items.forEach(function (it) {
          it.classList.toggle('is-active', it === closest);
        });
        if (closest) {
          var ds = closest.getAttribute('data-wheel-date');
          if (ds && ds !== selectedDate) {
            selectDay(ds);
          }
        }
      });

      function endHoldWheel() {
        if (holdTimer) { clearTimeout(holdTimer); holdTimer = null; }
        if (holdingWheel) {
          holdingWheel = false;
          toggleDayWheel(false);
        } else {
          showToast('오늘 글자를 꾹 누른 채 위아래로 움직여보세요.');
        }
      }

      heroWheelBtn.addEventListener('pointerup', endHoldWheel);
      heroWheelBtn.addEventListener('pointercancel', endHoldWheel);
    }

    var monthToggleBtn = document.getElementById('btn-month-toggle');
    if (monthToggleBtn) {
      monthToggleBtn.addEventListener('click', function (e) {
        e.stopPropagation();
        if (activeNav !== 'schedule') switchNav('schedule');
        toggleMonthDrawer();
      });
    }
    var prevMonthBtn = document.getElementById('btn-prev-month');
    if (prevMonthBtn) {
      prevMonthBtn.addEventListener('click', function (e) {
        e.stopPropagation();
        viewMonth -= 1;
        if (viewMonth < 1) { viewMonth = 12; viewYear -= 1; }
        renderMonthDrawer();
      });
    }
    var nextMonthBtn = document.getElementById('btn-next-month');
    if (nextMonthBtn) {
      nextMonthBtn.addEventListener('click', function (e) {
        e.stopPropagation();
        viewMonth += 1;
        if (viewMonth > 12) { viewMonth = 1; viewYear += 1; }
        renderMonthDrawer();
      });
    }
    var monthTodayBtn = document.getElementById('btn-month-today');
    if (monthTodayBtn) {
      monthTodayBtn.addEventListener('click', function (e) {
        e.stopPropagation();
        selectDay(TODAY);
        toggleMonthDrawer(false);
      });
    }
    var monthCollapseBtn = document.getElementById('btn-month-collapse');
    if (monthCollapseBtn) {
      monthCollapseBtn.addEventListener('click', function (e) {
        e.stopPropagation();
        toggleMonthDrawer(false);
      });
    }
    document.addEventListener('click', function (e) {
      if (!monthDrawerOpen) return;
      var drawer = document.getElementById('month-calendar-drawer');
      var toggleBtn = document.getElementById('btn-month-toggle');
      var stripMonthBtn = document.getElementById('btn-strip-month');
      if (drawer && !drawer.contains(e.target) &&
          (!toggleBtn || !toggleBtn.contains(e.target)) &&
          (!stripMonthBtn || !stripMonthBtn.contains(e.target))) {
        toggleMonthDrawer(false);
      }
    });

    document.querySelectorAll('[data-schedule-flex]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var val = btn.getAttribute('data-schedule-flex') || 'HARD';
        var flexInput = document.getElementById('schedule-flexibility');
        if (flexInput) flexInput.value = val;
        document.querySelectorAll('[data-schedule-flex]').forEach(function (b) {
          b.classList.toggle('is-active', b === btn);
        });
      });
    });

    var orbFab = document.getElementById('btn-orb-chat');
    if (orbFab) {
      var orbStartY = 0;
      var orbRawUp = 0;
      var orbPullY = 0;
      var orbDragging = false;

      // Rubber-band curve: pulls smoothly at first, then resists harder up to -74px
      function rubberUp(rawNegDy) {
        var d = Math.max(0, -rawNegDy);
        var maxRange = 74;
        return -maxRange * (1 - Math.exp(-d / 95));
      }

      orbFab.addEventListener('pointerdown', function (e) {
        orbDragging = true;
        orbStartY = e.clientY;
        orbRawUp = 0;
        orbPullY = 0;
        orbFab.style.transition = 'none';
        if (orbFab.setPointerCapture) orbFab.setPointerCapture(e.pointerId);
      });
      orbFab.addEventListener('pointermove', function (e) {
        if (!orbDragging) return;
        var dy = e.clientY - orbStartY;
        orbRawUp = Math.max(0, -dy);
        orbPullY = rubberUp(dy);
        var progress = Math.min(1, orbRawUp / 110);
        var scale = 1 + progress * 0.14;
        orbFab.style.transform =
          'translate3d(0, ' + orbPullY.toFixed(1) + 'px, 0) scale(' + scale.toFixed(3) + ')';
        if (window.PulseOrb && window.PulseOrb.setVortexDrag) {
          window.PulseOrb.setVortexDrag(progress * 1.15);
        }
      });
      function endOrbDrag() {
        if (!orbDragging) return;
        orbDragging = false;
        // Must pull up deliberately (>= 48px raw) OR quick tap (< 8px)
        var shouldOpen = orbRawUp >= 48 || orbRawUp < 8;
        if (shouldOpen) {
          openChatSheet(true);
          orbFab.style.transition = '';
          orbFab.style.transform = '';
        } else {
          orbFab.style.transition = 'transform 0.46s cubic-bezier(0.34, 1.45, 0.64, 1)';
          orbFab.style.transform = '';
          if (window.PulseOrb && window.PulseOrb.setVortexDrag) {
            window.PulseOrb.setVortexDrag(0);
          }
        }
      }
      orbFab.addEventListener('pointerup', endOrbDrag);
      orbFab.addEventListener('pointercancel', endOrbDrag);
    }

    var chatOrbDock = document.getElementById('chat-orb-dock');
    if (chatOrbDock) {
      var dockStartY = 0;
      var dockRawDown = 0;
      var dockDragging = false;

      function rubberDown(rawPosDy) {
        var d = Math.max(0, rawPosDy);
        var maxRange = 74;
        return maxRange * (1 - Math.exp(-d / 95));
      }

      chatOrbDock.addEventListener('pointerdown', function (e) {
        dockDragging = true;
        dockStartY = e.clientY;
        dockRawDown = 0;
        chatOrbDock.style.transition = 'none';
        if (chatOrbDock.setPointerCapture) chatOrbDock.setPointerCapture(e.pointerId);
      });
      chatOrbDock.addEventListener('pointermove', function (e) {
        if (!dockDragging) return;
        var dy = e.clientY - dockStartY;
        dockRawDown = Math.max(0, dy);
        var pullDown = rubberDown(dy);
        var progress = Math.min(1, dockRawDown / 110);
        chatOrbDock.style.transform = 'translate3d(0, ' + pullDown.toFixed(1) + 'px, 0) scale(' + (1 - progress * 0.08).toFixed(3) + ')';
        if (window.PulseOrb && window.PulseOrb.setVortexDrag) {
          window.PulseOrb.setVortexDrag(progress * 0.9);
        }
      });
      function endDockDrag() {
        if (!dockDragging) return;
        dockDragging = false;
        if (dockRawDown >= 48) {
          openChatSheet(false);
          chatOrbDock.style.transition = '';
          chatOrbDock.style.transform = '';
        } else {
          chatOrbDock.style.transition = 'transform 0.44s cubic-bezier(0.34, 1.45, 0.64, 1)';
          chatOrbDock.style.transform = '';
          if (window.PulseOrb && window.PulseOrb.setVortexDrag) {
            window.PulseOrb.setVortexDrag(0);
          }
        }
      }
      chatOrbDock.addEventListener('pointerup', endDockDrag);
      chatOrbDock.addEventListener('pointercancel', endDockDrag);
    }
    document.getElementById('btn-close-chat').addEventListener('click', function () {
      openChatSheet(false);
    });
    var chatMenuBtn = document.getElementById('btn-chat-menu');
    if (chatMenuBtn) {
      chatMenuBtn.addEventListener('click', function () {
        openChatSheet(false);
        openDemoSheet(true);
      });
    }
    var quickToggleBtn = document.getElementById('btn-chat-quick-toggle');
    var quickChips = document.getElementById('quick-chips');
    if (quickToggleBtn && quickChips) {
      quickToggleBtn.addEventListener('click', function () {
        quickChips.classList.toggle('hidden');
      });
    }
    var pendingChatImage = null;
    var photoInput = document.getElementById('chat-photo-input');
    var previewBar = document.getElementById('chat-image-preview-bar');
    var previewThumb = document.getElementById('chat-image-preview-thumb');
    var previewName = document.getElementById('chat-image-preview-name');
    var clearPhotoBtn = document.getElementById('btn-clear-chat-image');
    function clearPendingChatImage() {
      pendingChatImage = null;
      if (photoInput) photoInput.value = '';
      if (previewBar) previewBar.classList.add('hidden');
      if (previewThumb) previewThumb.src = '';
    }
    if (photoInput) {
      photoInput.addEventListener('change', function () {
        var f = photoInput.files && photoInput.files[0];
        if (!f) return;
        var reader = new FileReader();
        reader.onload = function (ev) {
          pendingChatImage = { file: f, dataUrl: ev.target.result, name: f.name };
          if (previewThumb) previewThumb.src = ev.target.result;
          if (previewName) previewName.textContent = f.name;
          if (previewBar) previewBar.classList.remove('hidden');
          if (quickChips) quickChips.classList.add('hidden');
        };
        reader.readAsDataURL(f);
      });
    }
    var chatInpEl = document.getElementById('chat-input');
    if (chatInpEl) {
      chatInpEl.addEventListener('paste', function (e) {
        var items = e.clipboardData && e.clipboardData.items;
        if (!items) return;
        for (var i = 0; i < items.length; i++) {
          if (items[i].type && items[i].type.indexOf('image/') === 0) {
            var file = items[i].getAsFile();
            if (file) {
              var reader = new FileReader();
              reader.onload = function (ev) {
                pendingChatImage = { file: file, dataUrl: ev.target.result, name: file.name || 'pasted-image.png' };
                if (previewThumb) previewThumb.src = ev.target.result;
                if (previewName) previewName.textContent = pendingChatImage.name;
                if (previewBar) previewBar.classList.remove('hidden');
              };
              reader.readAsDataURL(file);
              break;
            }
          }
        }
      });
    }
    if (clearPhotoBtn) {
      clearPhotoBtn.addEventListener('click', clearPendingChatImage);
    }
    var chatScrollBtn = document.getElementById('btn-chat-scroll-down');
    var chatMsgBox = document.getElementById('chat-messages');
    if (chatMsgBox && chatScrollBtn) {
      chatMsgBox.addEventListener('scroll', function () {
        var nearBottom = chatMsgBox.scrollTop + chatMsgBox.clientHeight >= chatMsgBox.scrollHeight - 40;
        chatScrollBtn.classList.toggle('hidden', nearBottom);
      });
      chatScrollBtn.addEventListener('click', function () {
        chatMsgBox.scrollTo({ top: chatMsgBox.scrollHeight, behavior: 'smooth' });
      });
    }
    document.getElementById('chat-sheet-backdrop').addEventListener('click', function (e) {
      if (e.target.id === 'chat-sheet-backdrop') openChatSheet(false);
    });

    var openDemoBtn = document.getElementById('btn-open-demo');
    if (openDemoBtn) {
      openDemoBtn.addEventListener('click', function () {
        openDemoSheet(true);
      });
    }
    document.getElementById('btn-close-demo').addEventListener('click', function () {
      openDemoSheet(false);
    });
    document.getElementById('demo-sheet-backdrop').addEventListener('click', function (e) {
      if (e.target.id === 'demo-sheet-backdrop') openDemoSheet(false);
    });
    bindSheetDrag('chat-sheet-backdrop', function () { openChatSheet(false); });
    bindSheetDrag('demo-sheet-backdrop', function () { openDemoSheet(false); });
    var floatBackdrop = document.getElementById('appt-float-backdrop');
    if (floatBackdrop) {
      floatBackdrop.addEventListener('click', function (e) {
        if (e.target.id === 'appt-float-backdrop') closeFloatingApptCard();
      });
    }
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') {
        closeFloatingApptCard();
        openChatSheet(false);
        openDemoSheet(false);
      }
    });

    function toggleActiveProfile() {
      if (!state || !state.active_profile) return;
      var next = state.active_profile.profile_id === 'profile_a' ? 'profile_b' : 'profile_a';
      selectProfile(next);
    }
    var profToggleBtn = document.getElementById('btn-profile-toggle');
    if (profToggleBtn) profToggleBtn.addEventListener('click', toggleActiveProfile);
    var heroProfPill = document.getElementById('btn-hero-profile-pill');
    if (heroProfPill) heroProfPill.addEventListener('click', toggleActiveProfile);

    document.querySelectorAll('[data-timeline-mode]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        timelineMode = btn.getAttribute('data-timeline-mode');
        renderTimeline();
      });
    });

    document.getElementById('btn-dock-copy').addEventListener('click', function () {
      var p = getLatestPendingDecision();
      if (p && p.reply_draft && navigator.clipboard) {
        navigator.clipboard.writeText(p.reply_draft).catch(function () {});
        showToast('답장 초안을 복사했습니다.');
      }
    });
    document.getElementById('btn-dock-share').addEventListener('click', function () {
      var p = getLatestPendingDecision();
      if (p && p.reply_draft) shareText(p.reply_draft);
    });
    document.getElementById('btn-dock-approve').addEventListener('click', function () {
      var p = getLatestPendingDecision();
      if (p) approveDecision(p.id);
    });
    document.getElementById('btn-dock-reject').addEventListener('click', function () {
      var rejRow = document.getElementById('dock-reject-row');
      var rejInput = document.getElementById('dock-reject-input');
      if (rejRow && !rejRow.classList.contains('is-open')) {
        rejRow.classList.add('is-open');
        rejRow.setAttribute('aria-hidden', 'false');
        if (rejInput) setTimeout(function () { rejInput.focus(); }, 120);
        return;
      }
      var p = getLatestPendingDecision();
      if (p) rejectDecision(p.id, (rejInput && rejInput.value.trim()) || '기존 일정 유지');
    });
    document.getElementById('btn-dock-reject-confirm').addEventListener('click', function () {
      var rejInput = document.getElementById('dock-reject-input');
      var p = getLatestPendingDecision();
      if (p) rejectDecision(p.id, (rejInput && rejInput.value.trim()) || '기존 일정 유지');
    });

    document.getElementById('chat-form').addEventListener('submit', function (e) {
      e.preventDefault();
      var input = document.getElementById('chat-input');
      var txt = input.value.trim();
      if (pendingChatImage && window.PulseChat && window.PulseChat.sendImageMessage) {
        var imgObj = pendingChatImage;
        clearPendingChatImage();
        input.value = '';
        window.PulseChat.sendImageMessage(imgObj, txt);
        return;
      }
      if (!txt) return;
      input.value = '';
      if (window.PulseChat) window.PulseChat.sendStreamMessage(txt);
    });
    document.querySelectorAll('.chip-btn').forEach(function (chip) {
      chip.addEventListener('click', function () {
        var prompt = chip.getAttribute('data-prompt');
        if (prompt && window.PulseChat) window.PulseChat.sendStreamMessage(prompt);
      });
    });

    var refreshLocationBtn = document.getElementById('btn-refresh-location');
    if (refreshLocationBtn) {
      refreshLocationBtn.addEventListener('click', function () {
        pushGeolocation();
        loadCurrentRoute(false);
        showToast('현재 위치 기준으로 경로를 다시 계산합니다.');
      });
    }

    document.getElementById('btn-close-schedule').addEventListener('click', function () {
      setSheetOpen('schedule-sheet-backdrop', false);
    });
    document.getElementById('schedule-sheet-backdrop').addEventListener('click', function (e) {
      if (e.target.id === 'schedule-sheet-backdrop') setSheetOpen('schedule-sheet-backdrop', false);
    });
    document.getElementById('schedule-form').addEventListener('submit', saveScheduleFromForm);
    document.getElementById('btn-delete-schedule').addEventListener('click', deleteSchedule);
    var scheduleLocInput = document.getElementById('schedule-location');
    if (scheduleLocInput) {
      var openSchedulePicker = function () {
        if (typeof window.openNaverPlacePicker === 'function') {
          window.openNaverPlacePicker({
            title: '일정 장소 선택',
            initialQuery: scheduleLocInput.value.trim(),
            lat: editingLatLng ? editingLatLng.lat : (state && state.user_location ? state.user_location.lat : undefined),
            lng: editingLatLng ? editingLatLng.lng : (state && state.user_location ? state.user_location.lng : undefined),
            onSelect: function (place) {
              scheduleLocInput.value = place.name || place.address || '';
              editingLatLng = { lat: Number(place.lat), lng: Number(place.lng) };
              editingPlaceSelected = place.name || place.address || '';
              hideLocationResults();
            }
          });
        }
      };
      scheduleLocInput.addEventListener('click', openSchedulePicker);
      var pickerBtn = document.getElementById('btn-schedule-pick-map');
      if (pickerBtn) pickerBtn.addEventListener('click', openSchedulePicker);
      scheduleLocInput.addEventListener('input', function (e) {
        editingLatLng = null;
        editingPlaceSelected = null;
        searchLocations(e.target.value);
      });
      scheduleLocInput.addEventListener('blur', function () {
        setTimeout(hideLocationResults, 160);
      });
    }
    var obHomeInput = document.getElementById('ob-home');
    if (obHomeInput) {
      obHomeInput.addEventListener('click', function () {
        if (typeof window.openNaverPlacePicker === 'function') {
          window.openNaverPlacePicker({
            title: '출발 동네 · 주소 선택',
            initialQuery: obHomeInput.value.trim(),
            lat: state && state.user_location ? state.user_location.lat : undefined,
            lng: state && state.user_location ? state.user_location.lng : undefined,
            onSelect: function (place) {
              obHomeInput.value = place.name || place.address || '';
            }
          });
        }
      });
    }
    bindSheetDrag('schedule-sheet-backdrop', function () { setSheetOpen('schedule-sheet-backdrop', false); });

    document.getElementById('custom-notif-form').addEventListener('submit', async function (e) {
      e.preventDefault();
      var room = document.getElementById('input-room').value.trim();
      var sender = document.getElementById('input-sender').value.trim();
      var text = document.getElementById('input-text').value.trim();
      if (!room || !sender || !text) return;
      var submitBtn = document.getElementById('btn-send-notif');
      setBusy(submitBtn, true, '전송 중...');
      if (window.PulseOrb) window.PulseOrb.setOrbState('THINKING', '알림 분석 중');
      try {
        saveLocalNotification({ room_title: room, sender: sender, text: text });
        var maskedNotif = maskNotificationForAI(text, sender, room);
        var res = await apiPost('/api/notifications/ingest', {
          package_name: 'com.kakao.talk',
          room_title: maskedNotif.masked_room,
          sender: maskedNotif.masked_sender,
          text: maskedNotif.masked_text,
          timestamp: ''
        });
        state = res.state;
        if (res.decision && res.decision.decision_type === 'ACTION_PROPOSED') {
          timelineMode = 'diff';
        }
        selectDay(TODAY);
        renderAll();
        openDemoSheet(false);
        showToast('알림을 반영했습니다.');
      } catch (err) {
        showToast('알림 전송 실패: ' + err.message);
        syncOrbFromState();
      } finally {
        setBusy(submitBtn, false);
      }
    });

    async function ingestTestNotification(room, sender, text, triggerBtn) {
      setBusy(triggerBtn, true, '분석 중...');
      if (window.PulseOrb) window.PulseOrb.setOrbState('THINKING', '알림 분석 중');
      try {
        saveLocalNotification({ room_title: room, sender: sender, text: text });
        var maskedNotif = maskNotificationForAI(text, sender, room);
        var res = await apiPost('/api/notifications/ingest', {
          package_name: 'com.kakao.talk',
          room_title: maskedNotif.masked_room,
          sender: maskedNotif.masked_sender,
          text: maskedNotif.masked_text,
          timestamp: ''
        });
        applyStateSnapshot(res.state, 'pc_test');
        var pcRes = document.getElementById('pc-test-result');
        if (pcRes && res.decision) {
          pcRes.textContent =
            '[' + res.decision.decision_type + '] ' + (res.decision.reason || '') +
            (res.decision.diff_summary ? '\n' + res.decision.diff_summary : '');
        }
        if (res.decision && (res.decision.decision_type === 'ACTION_PROPOSED' || res.decision.decision_type === 'HOLD')) {
          showToast('하루에게 새 메시지가 도착했어요.');
        } else if (res.decision) {
          showToast(sender + ' 알림 처리됨 (' + res.decision.decision_type + ')');
        }
      } catch (err) {
        showToast('알림 전송 실패: ' + err.message);
        syncOrbFromState();
      } finally {
        setBusy(triggerBtn, false);
      }
    }

    document.querySelectorAll('.pc-preset-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var room = btn.getAttribute('data-pc-room') || '민수';
        var sender = btn.getAttribute('data-pc-sender') || '민수';
        var text = btn.getAttribute('data-pc-text') || '';
        if (text) ingestTestNotification(room, sender, text, btn);
      });
    });

    var pcForm = document.getElementById('pc-notif-form');
    if (pcForm) {
      pcForm.addEventListener('submit', function (e) {
        e.preventDefault();
        var room = (document.getElementById('pc-room').value || '').trim();
        var sender = (document.getElementById('pc-sender').value || '').trim();
        var text = (document.getElementById('pc-text').value || '').trim();
        if (!room || !sender || !text) return;
        ingestTestNotification(room, sender, text, document.getElementById('btn-pc-send'));
      });
    }

    var pcResetBtn = document.getElementById('btn-pc-reset');
    if (pcResetBtn) {
      pcResetBtn.addEventListener('click', function () {
        document.getElementById('btn-reset').click();
        var pcRes = document.getElementById('pc-test-result');
        if (pcRes) pcRes.textContent = '모든 일정을 비우고 초기화했어요.';
      });
    }

    var resetBtnEl = document.getElementById('btn-reset');
    if (resetBtnEl) {
      resetBtnEl.addEventListener('click', async function () {
        var resetBtn = resetBtnEl;
      resetBtn.disabled = true;
      try {
        state = await apiPost('/api/reset', {});
        timelineMode = 'diff';
        expandedBlockId = null;
        updateOrbBadge(0);
        TODAY = (state.today || TODAY);
        selectedDate = TODAY;
        viewYear = parseInt(TODAY.slice(0, 4), 10);
        viewMonth = parseInt(TODAY.slice(5, 7), 10);
        selectDay(TODAY);
        habitsData = { patterns: [], insights: [] };
        habitsSignature = '';
        renderAll();
        refreshAdherence();
        refreshHabits();
        showToast('모든 일정을 비우고 초기화했습니다.');
      } catch (e) {
        showToast('초기화 실패: ' + e.message);
      } finally {
        resetBtn.disabled = false;
      }
      });
    }

    try {
      await loadInitialState();
    } catch (e) {
      if (e.message === 'HTTP 401') switchNav('user', true);
      else showToast('서버 연결 실패: ' + e.message);
    }

    var lastDecisionId = (getLatestDecision() && getLatestDecision().id) || '';
    var lastNotifCount = (state && state.notifications && state.notifications.length) || 0;

    async function refreshState(silent) {
      if (window.PulseChat && window.PulseChat.isStreaming && window.PulseChat.isStreaming()) {
        return;
      }
      try {
        var results = await Promise.all([apiGet('/api/state'), fetchAdherenceSafe(), fetchHabitsSafe()]);
        var nextState = results[0];
        var nextAdherence = results[1];
        var nextHabits = results[2];
        var adherenceChanged = nextAdherence !== null && setAdherenceItems(nextAdherence);
        var habitsChanged = false;
        if (nextHabits !== null) {
          var nextHabitsSig = habitsSignatureOf(nextHabits);
          if (nextHabitsSig !== habitsSignature) {
            habitsData = nextHabits;
            habitsSignature = nextHabitsSig;
            habitsChanged = true;
          }
        }
        var nextLatest = (nextState.decisions && nextState.decisions[0]) || null;
        var nextDecisionId = (nextLatest && nextLatest.id) || '';
        var nextNotifCount = (nextState.notifications && nextState.notifications.length) || 0;
        var changed = nextDecisionId !== lastDecisionId || nextNotifCount !== lastNotifCount || !silent;
        if (changed) {
          applyStateSnapshot(nextState, 'poll');
          lastDecisionId = nextDecisionId;
          lastNotifCount = nextNotifCount;
        } else {
          state = nextState;
        }
        if (adherenceChanged || habitsChanged) renderAll();
      } catch (_e) {
        // Ignore transient poll errors
      }
    }

    window.PulseAppRefresh = function () {
      refreshState(false);
    };
    window.PulsePhoneResult = function () {
      try {
        openChatSheet(true);
        refreshState(false).then(function () {
          openChatSheet(true);
        }).catch(function () {});
      } catch (_e) {}
    };
    window.PulsePhoneTaskSeen = window.PulsePhoneTaskSeen || {};
    window.PulseAppShare = shareText;
    window.PulseHandleBack = function () {
      var diffModal = document.getElementById('schedule-diff-modal');
      if (diffModal) { diffModal.remove(); return true; }
      var busModal = document.getElementById('transit-bus-modal');
      if (busModal) { busModal.remove(); return true; }
      var apptBack = document.getElementById('appt-float-backdrop');
      if (apptBack && !apptBack.classList.contains('hidden')) {
        closeFloatingApptCard();
        return true;
      }
      var chatBack = document.getElementById('chat-sheet-backdrop');
      if (chatBack && !chatBack.classList.contains('hidden')) {
        openChatSheet(false);
        return true;
      }
      var peopleView = document.getElementById('view-people');
      if (peopleView && !peopleView.classList.contains('hidden')) {
        switchNav('user', true);
        return true;
      }
      var pluginDetail = document.getElementById('view-plugin-detail');
      if (pluginDetail && !pluginDetail.classList.contains('hidden')) {
        var backBtn = document.getElementById('btn-plugin-back');
        if (backBtn) backBtn.click();
        else switchNav('plugins', true);
        return true;
      }
      if (navBackStack.length > 0) {
        var prev = navBackStack.pop();
        switchNav(prev || 'schedule', true);
        return true;
      }
      if (activeNav && activeNav !== 'schedule') {
        switchNav('schedule', true);
        return true;
      }
      return false;
    };
    if (window.history && window.history.pushState) {
      window.addEventListener('popstate', function () {
        if (window.PulseHandleBack && window.PulseHandleBack()) {
          try { window.history.pushState({ pulseroute: true }, ''); } catch (_e) {}
        }
      });
      try { window.history.pushState({ pulseroute: true }, ''); } catch (_e) {}
    }

    if (!window.EventSource) {
      setInterval(function () {
        if (document.visibilityState === 'visible') refreshState(true);
      }, 5000);
    }

      document.querySelectorAll('.chip-btn').forEach(function (chip) {
        chip.addEventListener('click', async function () {
          if (chip.getAttribute('data-late-rescue') === '1') {
            try {
              showToast('지금 기준 도착 시간 계산 중...');
              var res = await apiPost('/api/schedule/late-rescue', {});
              if (res && res.state) {
                state = res.state;
                renderAll();
              }
            } catch (err) {
              showToast('계산 실패: ' + err.message);
            }
            return;
          }
        });
      });

    if (window.HaruPeople) {
      window.HaruPeople.init({
        onToast: showToast,
        onNavigate: switchNav
      });
    }
    initUserAndSettings();
    initOnboarding();
    initBackgroundSync();
    if (window.HaruPlatform) {
      window.HaruPlatform.init({
        onToast: showToast,
        onStateSnapshot: applyStateSnapshot,
        onNavigate: switchNav,
        getSelectedDate: function () { return selectedDate; },
        isLoggedIn: function () { return Boolean(currentUser); }
      });
    }
  }

  var seenBgAlertIds = {};

  function notifyUserOfAlerts(alerts) {
    if (!Array.isArray(alerts) || !alerts.length) return;
    alerts.forEach(function (dec) {
      if (!dec || !dec.id || seenBgAlertIds[dec.id]) return;
      seenBgAlertIds[dec.id] = true;
      var body = dec.diff_summary || dec.reason || '하루가 새 일정 변경을 감지했어요.';
      if ('Notification' in window && Notification.permission === 'granted') {
        if ('serviceWorker' in navigator) {
          navigator.serviceWorker.ready.then(function (reg) {
            if (reg && reg.showNotification) {
              reg.showNotification('하루 · 새 일정 알림', { body: body, tag: dec.id });
            }
          }).catch(function () {});
        } else {
          try { new Notification('하루 · 새 일정 알림', { body: body, tag: dec.id }); } catch (_) {}
        }
      }
      showToast('하루 알림: ' + body);
    });
  }

  function pollPendingPhoneUseTasks() {
    if (!window.PulseNative || typeof window.PulseNative.startPhoneUse !== 'function') return;
    apiGet('/api/phone/use/tasks/pending?limit=1').then(function (res) {
      var tasks = res && Array.isArray(res.tasks) ? res.tasks : [];
      var task = tasks[0];
      if (!task || !task.id) return;
      var taskId = String(task.id);
      var goal = String(task.goal || '').trim();
      if (!goal) return;
      window.PulsePhoneTaskSeen = window.PulsePhoneTaskSeen || {};
      if (window.PulsePhoneTaskSeen[taskId]) return;
      window.PulsePhoneTaskSeen[taskId] = true;
      var msg = window.PulseNative.startPhoneUse(goal, taskId, task.source || 'app');
      if (msg && msg !== 'OK') {
        delete window.PulsePhoneTaskSeen[taskId];
      }
    }).catch(function () {});
  }

  function runBackgroundTick() {
    apiPost('/api/background/tick', {}).then(function (res) {
      if (res && res.state) applyStateSnapshot(res.state, 'bg_tick');
      refreshAdherence();
      refreshHabits();
      if (window.HaruPlatform) window.HaruPlatform.refreshAgentAlerts();
      if (res && Array.isArray(res.alerts) && res.alerts.length) {
        notifyUserOfAlerts(res.alerts);
      }
      pollPendingPhoneUseTasks();
    }).catch(function () {});
  }

  function initBackgroundSync() {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/static/sw.js?v=145').catch(function () {});
    }
    if ('Notification' in window && Notification.permission === 'default') {
      document.addEventListener('click', function askNotifOnce() {
        document.removeEventListener('click', askNotifOnce);
        Notification.requestPermission().catch(function () {});
      }, { once: true });
    }
    setInterval(runBackgroundTick, 25000);
    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState === 'visible') {
        refreshCaptureWarning();
        eventStreamAuthBlocked = false;
        runBackgroundTick();
        pollPendingPhoneUseTasks();
        pushGeolocation(false);
        connectEventStream();
        if (navigator.clipboard && navigator.clipboard.readText) {
          navigator.clipboard.readText().then(function (clip) {
            var txt = String(clip || '').trim();
            if (txt && txt.length >= 4 && txt.length <= 300) {
              apiPost('/api/context/screen', { text: txt, source_app: 'clipboard' }).catch(function () {});
            }
          }).catch(function () {});
        }
      } else {
        closeEventStream();
      }
    });
    window.addEventListener('online', function () {
      eventStreamAuthBlocked = false;
      runBackgroundTick();
      connectEventStream();
    });
    window.addEventListener('pagehide', closeEventStream);
    window.addEventListener('beforeunload', closeEventStream);
  }

  var AUTH_TOKEN_KEY = 'haru_auth_token';
  var currentUser = null;
  var authMode = 'login';

  function getAuthHeaders(extra) {
    var h = Object.assign({}, extra || {});
    var tok = '';
    try { tok = localStorage.getItem(AUTH_TOKEN_KEY) || ''; } catch (_e) {}
    if (tok) h['Authorization'] = 'Bearer ' + tok;
    return h;
  }

  var AUTOMATION_EVENT_LABELS = {
    'time.departure_window': '출발 임박',
    'time.event_ended': '일정 종료',
    'time.review': '정기 점검',
    'time.day_start': '하루 시작',
    'location.updated': '위치 변경',
    'schedule.changed': '일정 변경',
    'notification.received': '알림 분석',
    'external.hook': '외부 훅'
  };

  function renderAutomationHookList(events) {
    var listEl = document.getElementById('automation-hook-list');
    if (!listEl) return;
    var items = Array.isArray(events) ? events.slice(0, 4) : [];
    if (!items.length) {
      listEl.innerHTML = '<div class="automation-hook-row"><div class="automation-hook-copy">아직 기록된 이벤트 훅이 없어요.</div></div>';
      return;
    }
    listEl.innerHTML = items.map(function (ev) {
      var status = String(ev.status || 'DONE');
      var badgeText = status === 'APPLIED' ? '자동 반영' : status === 'DONE' ? '완료' : status === 'SKIPPED' ? '건너뜀' : status === 'FAILED' ? '실패' : status === 'PENDING' ? '대기' : status;
      var badgeCls = status === 'APPLIED' ? ' is-applied' : (status === 'FAILED' ? ' is-failed' : (status === 'PENDING' ? ' is-pending' : ''));
      var label = AUTOMATION_EVENT_LABELS[ev.event_type] || ev.event_type || '훅';
      var summary = ev.result_summary || ev.error || ev.source || '';
      var when = String(ev.processed_at || ev.created_at || '');
      var timeText = when.length >= 16 ? when.slice(5, 10) + ' ' + when.slice(11, 16) : when;
      return (
        '<div class="automation-hook-row" data-hook-id="' + esc(String(ev.id || '')) + '">' +
          '<span class="automation-hook-badge' + badgeCls + '">' + esc(badgeText) + '</span>' +
          '<div class="automation-hook-copy">' +
            '<div>' + esc(label) + '</div>' +
            '<div class="automation-hook-summary">' + esc(summary) + '</div>' +
            '<div class="automation-hook-time">' + esc(timeText) + '</div>' +
          '</div>' +
        '</div>'
      );
    }).join('');
  }

  function renderAutomationPanel(data) {
    if (!data || !data.config) return;
    var cfg = data.config;
    var enabledEl = document.getElementById('setting-ai-automation');
    var autoApplyEl = document.getElementById('setting-ai-auto-apply');
    if (enabledEl) enabledEl.checked = cfg.enabled !== false;
    if (autoApplyEl) autoApplyEl.checked = cfg.auto_apply === true;
    var statusEl = document.getElementById('automation-status-label');
    if (statusEl) {
      if (!data.daemon_enabled) {
        statusEl.textContent = '서버 상시 데몬 꺼짐';
      } else if (cfg.enabled === false) {
        statusEl.textContent = '일시 중지됨';
      } else {
        var interval = data.interval_seconds ? Math.round(Number(data.interval_seconds)) : 15;
        var lastCycle = String(cfg.last_cycle_at || '');
        var suffix = lastCycle.length >= 16 ? ' · 최근 ' + lastCycle.slice(11, 16) : '';
        statusEl.textContent = '상시 가동 중 · ' + interval + '초 주기' + suffix;
      }
    }
    renderAutomationHookList(data.events || []);
  }

  async function loadAutomationStatus() {
    try {
      var data = await apiGet('/api/automation');
      renderAutomationPanel(data);
    } catch (_e) {}
  }

  async function waitForCallJob(jobId, maxAttempts) {
    var attempts = maxAttempts || 300;
    for (var i = 0; i < attempts; i++) {
      await new Promise(function (resolve) { setTimeout(resolve, 3000); });
      try {
        var job = await apiGet('/api/plugins/call/jobs/' + encodeURIComponent(jobId));
        if (job && job.status === 'DONE' && job.result) return job.result;
        if (job && job.status === 'ERROR') {
          throw new Error(job.error || '통화 전사에 실패했어요.');
        }
      } catch (err) {
        if (err && err.message && err.message.indexOf('전사에 실패') !== -1) throw err;
      }
    }
    throw new Error('전사 시간이 오래 걸려요. 잠시 후 통화 기록에서 확인해 주세요.');
  }

  async function waitForCallUpload(data) {
    if (data && data.pending && data.job_id) {
      showToast('통화 전사 중... 길게 걸릴 수 있어요.');
      return await waitForCallJob(data.job_id, 300);
    }
    return data;
  }

  function refreshCaptureWarning() {
    var warn = document.getElementById('capture-warning');
    if (!warn) return;
    if (!window.PulseNative || typeof window.PulseNative.isNotificationListenerEnabled !== 'function') {
      warn.classList.add('hidden');
      return;
    }
    var enabled = true;
    try {
      enabled = !!window.PulseNative.isNotificationListenerEnabled();
    } catch (_e) {
      enabled = true;
    }
    warn.classList.toggle('hidden', enabled);
  }
  window.PulseCaptureRefresh = refreshCaptureWarning;

  async function loadDiagnostics() {
    var el = document.getElementById('settings-diagnostics-label');
    if (!el) return;
    try {
      var data = await apiGet('/api/diagnostics');
      if (!data || !data.version) return;
      var parts = ['v' + data.version];
      var db = data.db || {};
      if (db.decisions_total != null) {
        parts.push('결정 ' + db.decisions_total + ' · 조용함 ' + Math.round(Number(db.silent_ratio || 0) * 100) + '%');
      }
      if (db.db_size_bytes != null) {
        parts.push('DB ' + (Number(db.db_size_bytes) / 1048576).toFixed(1) + 'MB');
      }
      var hb = (data.device && data.device.proactive_heartbeat) || {};
      if (hb && hb.at) {
        parts.push('앱 폴링 ' + String(hb.at).slice(5, 16) + (hb.client && hb.client !== 'unknown' ? ' (' + hb.client + (hb.app_version ? ' ' + hb.app_version : '') + ')' : ''));
      } else {
        parts.push('앱 폴링 기록 없음');
      }
      var auto = data.automation || {};
      if (auto.last_error) {
        parts.push('최근 오류: ' + String(auto.last_error).slice(0, 48));
      } else if (auto.last_success_at) {
        parts.push('자동화 성공 ' + String(auto.last_success_at).slice(5, 16));
      }
      var loc = (data.device && data.device.location) || {};
      if (loc.updated_at) parts.push('위치 ' + String(loc.updated_at).slice(5, 16));
      var cap = (data.device && data.device.capture_status) || {};
      if (cap.updated_at) {
        parts.push('알림 수집 ' + (cap.notification_listener ? '허용' : '꺼짐') + ' ' + String(cap.updated_at).slice(5, 16));
      }
      el.textContent = parts.join(' · ');
    } catch (_e) {
      el.textContent = '진단 정보를 불러오지 못했어요.';
    }
  }

  async function updateAutomationConfig(patch) {
    try {
      var data = await apiPatch('/api/automation', patch);
      renderAutomationPanel(data);
      loadDiagnostics();
      showToast(patch.enabled === false ? '24시간 AI 이벤트 훅을 일시 중지했어요.' :
        patch.enabled === true ? '24시간 AI 이벤트 훅을 켰어요.' :
        patch.auto_apply === false ? '안전 자동 반영을 끄고 모든 변경을 승인 대기로 전환했어요.' : '안전한 변경을 자동 반영해요 (이동·유연 일정·새 약속, 되돌리기 가능).');
    } catch (_e) {
      showToast('자동화 설정을 저장하지 못했어요.');
    }
  }

  var lastUserPanelsSyncAt = 0;

  function renderUserSheet(forceRefreshPanels) {
    var loggedOutEl = document.getElementById('auth-logged-out');
    var loggedInEl = document.getElementById('auth-logged-in');
    var serverPill = document.getElementById('user-server-pill');
    var serverUrlEl = document.getElementById('settings-server-url');

    var isOracle = location.hostname.indexOf('sslip.io') !== -1 || location.hostname.indexOf('168.107.20.114') !== -1;
    if (serverPill) serverPill.textContent = isOracle ? 'Oracle' : 'Local';
    if (serverUrlEl) serverUrlEl.textContent = isOracle ? 'Oracle Cloud (' + location.host + ')' : location.origin;

    if (currentUser) {
      if (loggedOutEl) loggedOutEl.classList.add('hidden');
      if (loggedInEl) loggedInEl.classList.remove('hidden');
      var name = currentUser.display_name || currentUser.username || '사용자';
      var avatarEl = document.getElementById('user-avatar-initials');
      var nameEl = document.getElementById('user-display-name');
      var handleEl = document.getElementById('user-handle');
      if (avatarEl) avatarEl.textContent = name.slice(0, 1).toUpperCase();
      if (nameEl) nameEl.textContent = name;
      if (handleEl) handleEl.textContent = '@' + (currentUser.username || 'user');
    } else {
      if (loggedOutEl) loggedOutEl.classList.remove('hidden');
      if (loggedInEl) loggedInEl.classList.add('hidden');
    }

    var activeTransport = (currentUser && currentUser.settings && currentUser.settings.preferred_transport) ||
      (state && state.active_profile && state.active_profile.preferred_transport) || 'TRANSIT';
    document.querySelectorAll('#settings-transport-seg .seg-btn').forEach(function (btn) {
      btn.classList.toggle('is-active', btn.getAttribute('data-transport') === activeTransport);
    });

    var proactiveEl = document.getElementById('setting-proactive-chat');
    var autoRouteEl = document.getElementById('setting-auto-route');
    if (proactiveEl && currentUser && currentUser.settings) {
      proactiveEl.checked = currentUser.settings.proactive_chat !== false;
    }
    if (autoRouteEl && currentUser && currentUser.settings) {
      autoRouteEl.checked = currentUser.settings.auto_route !== false;
    }
    var locLabelEl = document.getElementById('settings-location-label');
    if (locLabelEl) {
      var uLoc = state && state.user_location;
      locLabelEl.textContent = (uLoc && uLoc.label) ? uLoc.label : '위치 권한 필요 (눌러서 허용)';
    }
    renderPersonaEntryCard();
    var nowMs = Date.now();
    if (forceRefreshPanels || (nowMs - lastUserPanelsSyncAt > 12000)) {
      lastUserPanelsSyncAt = nowMs;
      loadAutomationStatus();
      loadDiagnostics();
      if (window.HaruPlatform) window.HaruPlatform.refreshUserPanels();
      if (window.HaruPeople) window.HaruPeople.refreshSummary();
    }
  }

  async function restoreAuthSession() {
    var tok = '';
    try { tok = localStorage.getItem(AUTH_TOKEN_KEY) || ''; } catch (_e) {}
    if (!tok) {
      renderUserSheet();
      return;
    }
    try {
      var res = await fetch('/api/auth/me', { headers: getAuthHeaders() });
      if (res.ok) {
        var data = await res.json();
        currentUser = data.user || null;
      } else {
        currentUser = null;
        try { localStorage.removeItem(AUTH_TOKEN_KEY); } catch (_e) {}
      }
    } catch (_e) {
      currentUser = null;
    }
    renderUserSheet();
  }

  async function saveUserSettings(patch) {
    try {
      var res = await fetch('/api/settings', {
        method: 'PATCH',
        headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify(patch),
      });
      var data = await res.json();
      if (res.ok) {
        if (data.user) currentUser = data.user;
        if (data.state) applyStateSnapshot(data.state, 'settings');
        renderUserSheet();
        showToast('설정을 저장했습니다.');
      }
    } catch (e) {
      showToast('설정 저장 실패: ' + e.message);
    }
  }

  var googleClientId = '';

  async function handleGoogleCredentialResponse(response) {
    var errBox = document.getElementById('auth-error');
    if (errBox) errBox.classList.add('hidden');
    if (!response || !response.credential) return;
    try {
      var res = await fetch('/api/auth/google', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ credential: response.credential }),
      });
      var data = await res.json();
      if (!res.ok) {
        if (errBox) {
          errBox.textContent = data.detail || 'Google 로그인에 실패했습니다.';
          errBox.classList.remove('hidden');
        }
        return;
      }
      try { localStorage.setItem(AUTH_TOKEN_KEY, data.token || ''); } catch (_e) {}
      currentUser = data.user || null;
      renderUserSheet();
      reconnectEventStream();
      showToast((currentUser && currentUser.display_name ? currentUser.display_name + '님, ' : '') + 'Google 계정으로 로그인했어요!');
    } catch (err) {
      if (errBox) {
        errBox.textContent = 'Google 로그인 연결 오류: ' + err.message;
        errBox.classList.remove('hidden');
      }
    }
  }

  async function initGoogleSignIn() {
    var fallbackBtn = document.getElementById('btn-google-fallback');
    try {
      var res = await fetch('/api/auth/config');
      if (res.ok) {
        var cfg = await res.json();
        googleClientId = (cfg && cfg.google_client_id) || '';
      }
    } catch (_e) {}

    if (fallbackBtn) {
      fallbackBtn.addEventListener('click', function () {
        if (!googleClientId) {
          var errBox = document.getElementById('auth-error');
          if (errBox) {
            errBox.textContent = 'Google OAuth Client ID(GOOGLE_CLIENT_ID)가 서버 .env에 아직 설정되지 않았습니다.';
            errBox.classList.remove('hidden');
          }
          return;
        }
        window.location.href = '/api/auth/google/start';
      });
    }

    try {
      var params = new URLSearchParams(window.location.search);
      var gToken = params.get('google_token');
      var aErr = params.get('auth_error');
      if (gToken) {
        try { localStorage.setItem(AUTH_TOKEN_KEY, gToken); } catch (_e) {}
        params.delete('google_token');
        var cleanUrl = window.location.pathname + (params.toString() ? '?' + params.toString() : '');
        window.history.replaceState({}, '', cleanUrl);
        await restoreAuthSession();
        reconnectEventStream();
        switchNav('user');
        showToast('Google 계정으로 로그인했어요!');
      } else if (aErr) {
        params.delete('auth_error');
        var cleanErrUrl = window.location.pathname + (params.toString() ? '?' + params.toString() : '');
        window.history.replaceState({}, '', cleanErrUrl);
        switchNav('user');
        showToast('Google 로그인 오류: ' + aErr);
      }
    } catch (_e) {}
  }

  var ONBOARDING_DONE_KEY = 'haru_onboarding_done';
  var onboardingChecked = false;
  var obSelectedTransport = 'TRANSIT';

  function renderPersonaEntryCard() {
    var titleEl = document.getElementById('persona-entry-title');
    var sumEl = document.getElementById('persona-entry-summary');
    var p = (state && state.user_persona) || {};
    var school = String(p.school || '').trim();
    var resolvedName = p.campus_resolved && p.campus_resolved.name ? p.campus_resolved.name : school;
    var home = String(p.home_area || '').trim();
    var major = String(p.major || '').trim();
    var name = String(p.name || '').trim();
    if (titleEl) {
      if (resolvedName || name) {
        titleEl.textContent = [name, resolvedName].filter(Boolean).join(' · ');
      } else {
        titleEl.textContent = '학교 · 동네 정보를 등록해보세요';
      }
    }
    if (sumEl) {
      var parts = [major, home ? ('출발 ' + home) : '', p.age ? (p.age + '세') : ''].filter(Boolean);
      sumEl.textContent = parts.length ? parts.join(' · ') : '내 대학을 등록하면 정확한 캠퍼스 위치로 동선을 계산해요';
    }
  }

  function openOnboardingModal() {
    var bd = document.getElementById('onboarding-backdrop');
    if (!bd) return;
    var p = (state && state.user_persona) || {};
    var setVal = function (id, val) {
      var el = document.getElementById(id);
      if (el) el.value = val || '';
    };
    setVal('ob-name', p.name || '');
    setVal('ob-school', p.school || '');
    setVal('ob-home', p.home_area || '');
    var activeTr = (currentUser && currentUser.settings && currentUser.settings.preferred_transport) ||
      (state && state.active_profile && state.active_profile.preferred_transport) || 'TRANSIT';
    obSelectedTransport = activeTr === 'TAXI_ALLOWED' ? 'TAXI_ALLOWED' : 'TRANSIT';
    document.querySelectorAll('#ob-transport-seg .seg-btn').forEach(function (b) {
      b.classList.toggle('is-active', b.getAttribute('data-ob-transport') === obSelectedTransport);
    });
    document.querySelectorAll('#ob-school-chips .ob-chip').forEach(function (chip) {
      chip.classList.toggle('is-active', chip.getAttribute('data-ob-school') === (p.school || ''));
    });
    bd.classList.remove('hidden');
    requestAnimationFrame(function () {
      bd.classList.add('is-open');
    });
  }

  function closeOnboardingModal(markDone) {
    var bd = document.getElementById('onboarding-backdrop');
    if (!bd) return;
    if (markDone) {
      try { localStorage.setItem(ONBOARDING_DONE_KEY, '1'); } catch (_e) {}
    }
    bd.classList.remove('is-open');
    setTimeout(function () {
      bd.classList.add('hidden');
    }, 240);
  }

  function maybeAutoOpenOnboarding() {
    if (onboardingChecked || !state) return;
    onboardingChecked = true;
    var ob = state.onboarding || null;
    var p = state.user_persona || {};
    var started = !!(ob && ob.started);
    var needed = ob ? !!ob.needed : false;
    if (!ob) {
      var hasAny = Boolean((p.school || '').trim() || (p.home_area || '').trim() || (p.name || '').trim());
      needed = !hasAny && p.onboarding_done !== '1';
    }
    if (!started && !needed) return;
    if (started) {
      setTimeout(function () {
        openChatSheet(true);
      }, 450);
      return;
    }
    setTimeout(async function () {
      openChatSheet(true);
      try {
        var res = await apiPost('/api/onboarding/start', {});
        if (res && res.state) applyStateSnapshot(res.state, 'onboarding');
        openChatSheet(true);
      } catch (_e) {}
    }, 450);
  }

  function initOnboarding() {
    var openBtn = document.getElementById('btn-open-onboarding');
    if (openBtn) {
      openBtn.addEventListener('click', openOnboardingModal);
    }
    var skipBtn = document.getElementById('btn-ob-skip');
    if (skipBtn) {
      skipBtn.addEventListener('click', function () {
        closeOnboardingModal(true);
      });
    }
    var chips = document.getElementById('ob-school-chips');
    if (chips) {
      chips.addEventListener('click', function (e) {
        var chip = e.target && e.target.closest ? e.target.closest('[data-ob-school]') : null;
        if (!chip) return;
        var val = chip.getAttribute('data-ob-school') || '';
        var inp = document.getElementById('ob-school');
        if (inp) inp.value = val;
        chips.querySelectorAll('.ob-chip').forEach(function (c) {
          c.classList.toggle('is-active', c === chip);
        });
      });
    }
    var trSeg = document.getElementById('ob-transport-seg');
    if (trSeg) {
      trSeg.addEventListener('click', function (e) {
        var btn = e.target && e.target.closest ? e.target.closest('[data-ob-transport]') : null;
        if (!btn) return;
        obSelectedTransport = btn.getAttribute('data-ob-transport') || 'TRANSIT';
        trSeg.querySelectorAll('.seg-btn').forEach(function (b) {
          b.classList.toggle('is-active', b === btn);
        });
      });
    }
    var form = document.getElementById('onboarding-form');
    if (form) {
      form.addEventListener('submit', async function (e) {
        e.preventDefault();
        var saveBtn = document.getElementById('btn-ob-save');
        if (saveBtn) saveBtn.disabled = true;
        var payload = {
          name: (document.getElementById('ob-name')?.value || '').trim(),
          school: (document.getElementById('ob-school')?.value || '').trim(),
          home_area: (document.getElementById('ob-home')?.value || '').trim(),
          onboarding_done: '1',
          onboarding_started: '0'
        };
        try {
          var res = await apiPost('/api/user/persona', payload);
          if (obSelectedTransport) {
            await fetch('/api/settings', {
              method: 'PATCH',
              headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
              body: JSON.stringify({ preferred_transport: obSelectedTransport })
            }).catch(function () {});
          }
          if (res && res.state) {
            applyStateSnapshot(res.state, 'profile');
          } else {
            await refreshState(false);
          }
          renderPersonaEntryCard();
          closeOnboardingModal(true);
          var cName = res && res.state && res.state.user_persona && res.state.user_persona.campus_resolved && res.state.user_persona.campus_resolved.name;
          showToast(cName ? (cName + ' 위치로 시간표를 맞췄어요.') : '내 정보를 저장했어요.');
        } catch (err) {
          showToast('저장 실패: ' + (err && err.message || '오류'));
        } finally {
          if (saveBtn) saveBtn.disabled = false;
        }
      });
    }
  }

  function initUserAndSettings() {
    restoreAuthSession();
    initGoogleSignIn();

    var settingsTabs = document.getElementById('settings-tabs-seg');
    if (settingsTabs) {
      settingsTabs.addEventListener('click', function (e) {
        var btn = e.target && e.target.closest ? e.target.closest('[data-settings-tab]') : null;
        if (!btn) return;
        var tab = btn.getAttribute('data-settings-tab') || 'account';
        settingsTabs.querySelectorAll('[data-settings-tab]').forEach(function (b) {
          var on = b === btn;
          b.classList.toggle('is-active', on);
          b.setAttribute('aria-selected', on ? 'true' : 'false');
        });
        document.querySelectorAll('#view-user [data-settings-panel]').forEach(function (panel) {
          panel.classList.toggle('hidden', panel.getAttribute('data-settings-panel') !== tab);
        });
        var scroller = document.querySelector('#view-user .user-sheet-scroll');
        if (scroller) scroller.scrollTop = 0;
      });
    }

    var closeBtn = document.getElementById('btn-close-user');
    if (closeBtn) {
      closeBtn.addEventListener('click', function () {
        setSheetOpen('user-sheet-backdrop', false);
        setActiveNavTab('schedule');
      });
    }
    var userBackdrop = document.getElementById('user-sheet-backdrop');
    if (userBackdrop) {
      userBackdrop.addEventListener('click', function (e) {
        if (e.target.id === 'user-sheet-backdrop') {
          setSheetOpen('user-sheet-backdrop', false);
          setActiveNavTab('schedule');
        }
      });
    }

    document.querySelectorAll('.auth-mode-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        authMode = btn.getAttribute('data-auth-mode') || 'login';
        document.querySelectorAll('.auth-mode-btn').forEach(function (b) {
          b.classList.toggle('is-active', b === btn);
        });
        var nameField = document.getElementById('auth-name-field');
        var submitBtn = document.getElementById('btn-auth-submit');
        var errBox = document.getElementById('auth-error');
        if (nameField) nameField.classList.toggle('hidden', authMode !== 'register');
        if (submitBtn) submitBtn.textContent = authMode === 'register' ? '회원가입' : '로그인';
        if (errBox) errBox.classList.add('hidden');
      });
    });

    var authForm = document.getElementById('auth-form');
    if (authForm) {
      authForm.addEventListener('submit', async function (e) {
        e.preventDefault();
        var errBox = document.getElementById('auth-error');
        if (errBox) errBox.classList.add('hidden');
        var username = (document.getElementById('auth-username').value || '').trim();
        var password = document.getElementById('auth-password').value || '';
        var displayName = (document.getElementById('auth-display-name').value || '').trim();
        var endpoint = authMode === 'register' ? '/api/auth/register' : '/api/auth/login';
        var payload = authMode === 'register'
          ? { username: username, password: password, display_name: displayName }
          : { username: username, password: password };
        try {
          var res = await fetch(endpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          var data = await res.json();
          if (!res.ok) {
            if (errBox) {
              errBox.textContent = data.detail || '로그인에 실패했습니다.';
              errBox.classList.remove('hidden');
            }
            return;
          }
          try { localStorage.setItem(AUTH_TOKEN_KEY, data.token || ''); } catch (_e) {}
          currentUser = data.user || null;
          document.getElementById('auth-password').value = '';
          renderUserSheet();
          try { await loadInitialState(); } catch (stateErr) { showToast('\uCD08\uAE30 \uC0C1\uD0DC\uB97C \uBD88\uB7EC\uC624\uC9C0 \uBABB\uD588\uC2B5\uB2C8\uB2E4: ' + stateErr.message); }
          reconnectEventStream();
          showToast((currentUser && currentUser.display_name ? currentUser.display_name + '님, ' : '') + '환영해요!');
        } catch (err) {
          if (errBox) {
            errBox.textContent = '서버 연결 오류: ' + err.message;
            errBox.classList.remove('hidden');
          }
        }
      });
    }

    var logoutBtn = document.getElementById('btn-logout');
    if (logoutBtn) {
      logoutBtn.addEventListener('click', async function () {
        try {
          await fetch('/api/auth/logout', { method: 'POST', headers: getAuthHeaders() });
        } catch (_e) {}
        try { localStorage.removeItem(AUTH_TOKEN_KEY); } catch (_e) {}
        currentUser = null;
        renderUserSheet();
        reconnectEventStream();
        showToast('로그아웃되었습니다.');
      });
    }

    document.querySelectorAll('#settings-transport-seg .seg-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var transport = btn.getAttribute('data-transport');
        saveUserSettings({ preferred_transport: transport });
      });
    });

    var proactiveEl = document.getElementById('setting-proactive-chat');
    if (proactiveEl) {
      proactiveEl.addEventListener('change', function () {
        saveUserSettings({ proactive_chat: !!proactiveEl.checked });
      });
    }

    var autoRouteEl = document.getElementById('setting-auto-route');
    if (autoRouteEl) {
      autoRouteEl.addEventListener('change', function () {
        saveUserSettings({ auto_route: !!autoRouteEl.checked });
      });
    }

    var aiAutomationEl = document.getElementById('setting-ai-automation');
    if (aiAutomationEl) {
      aiAutomationEl.addEventListener('change', function () {
        updateAutomationConfig({ enabled: !!aiAutomationEl.checked });
      });
    }
    var aiAutoApplyEl = document.getElementById('setting-ai-auto-apply');
    if (aiAutoApplyEl) {
      aiAutoApplyEl.addEventListener('change', function () {
        updateAutomationConfig({ auto_apply: !!aiAutoApplyEl.checked });
      });
    }
    var aiTickBtn = document.getElementById('btn-ai-tick');
    if (aiTickBtn) {
      aiTickBtn.addEventListener('click', async function () {
        try {
          var tickRes = await apiPost('/api/automation/tick', {});
          if (tickRes && tickRes.state) {
            state = tickRes.state;
            renderAll();
          }
          await loadAutomationStatus();
          showToast('이벤트 훅 점검을 실행했어요.');
        } catch (_e) {
          showToast('이벤트 훅 점검에 실패했어요.');
        }
      });
    }

    var phoneAgentItem = document.getElementById('settings-phone-agent-item');
    var phoneAgentBtn = document.getElementById('btn-open-phone-agent');
    if (phoneAgentItem && phoneAgentBtn && window.PulseNative && typeof window.PulseNative.getPhoneAgentConfig === 'function') {
      phoneAgentItem.classList.remove('hidden');
      var updatePaSettingBtn = function () {
        var cfg = {};
        try { cfg = JSON.parse(window.PulseNative.getPhoneAgentConfig() || '{}'); } catch (_e) {}
        var missing = !cfg.hasAccessibility || !cfg.hasOverlay;
        phoneAgentBtn.textContent = missing ? '권한 켜기' : '채팅으로 시키기';
      };
      updatePaSettingBtn();
      phoneAgentBtn.addEventListener('click', function () {
        var cfg = {};
        try { cfg = JSON.parse(window.PulseNative.getPhoneAgentConfig() || '{}'); } catch (_e) {}
        if (!cfg.hasAccessibility || !cfg.hasOverlay) {
          if (typeof window.PulseNative.requestPhoneAgentPermissions === 'function') {
            window.PulseNative.requestPhoneAgentPermissions();
          }
          setTimeout(updatePaSettingBtn, 1200);
          return;
        }
        if (typeof openChatSheet === 'function') openChatSheet();
        var ci = document.getElementById('chat-input');
        if (ci) {
          ci.placeholder = '예: 에타 열어줘 / 크롬에서 날씨 검색해줘';
          ci.focus();
        }
      });
    }

    var userLocBtn = document.getElementById('btn-settings-location');
    if (userLocBtn) {
      userLocBtn.addEventListener('click', function () {
        pushGeolocation(true);
      });
    }

    var diagRefreshBtn = document.getElementById('btn-settings-diagnostics-refresh');
    if (diagRefreshBtn) {
      diagRefreshBtn.addEventListener('click', function () {
        loadDiagnostics();
      });
    }

    var captureEnableBtn = document.getElementById('btn-enable-capture');
    if (captureEnableBtn) {
      captureEnableBtn.addEventListener('click', function () {
        if (window.PulseNative && typeof window.PulseNative.openNotificationListenerSettings === 'function') {
          window.PulseNative.openNotificationListenerSettings();
        } else {
          showToast('Android 앱 설정에서 알림 접근 권한을 켜주세요.');
        }
      });
    }
    refreshCaptureWarning();

    var bgLocItem = document.getElementById('settings-bg-location-item');
    var bgLocEl = document.getElementById('setting-bg-location');
    if (bgLocItem && bgLocEl && window.PulseNative && typeof window.PulseNative.isBackgroundLocationEnabled === 'function') {
      bgLocItem.classList.remove('hidden');
      try {
        bgLocEl.checked = !!window.PulseNative.isBackgroundLocationEnabled();
      } catch (_e) {}
      bgLocEl.addEventListener('change', function () {
        var enabled = !!bgLocEl.checked;
        var prev = !enabled;
        try {
          window.PulseNative.setBackgroundLocationEnabled(enabled);
          showToast(enabled
            ? '백그라운드 실시간 위치를 켰어요. 권한을 허용하면 앱이 닫혀 있어도 위치를 갱신해요.'
            : '백그라운드 실시간 위치를 껐어요.');
        } catch (_e) {
          bgLocEl.checked = prev;
          showToast('백그라운드 위치 설정 변경에 실패했어요.');
        }
      });
    }

    var shareSlotsBtn = document.getElementById('btn-share-free-slots');
    if (shareSlotsBtn) {
      shareSlotsBtn.addEventListener('click', async function () {
        try {
          var sr = await apiPost('/api/share/create', {});
          if (sr && sr.url) {
            if (navigator.clipboard && navigator.clipboard.writeText) {
              try { await navigator.clipboard.writeText(sr.url); } catch (_e) {}
            }
            showToast('빈 시간 공유 링크를 복사했어요!');
            appendChatBubble('assistant', '친구에게 보낼 **빈 시간 공유 링크**를 만들었어요!\n' + sr.url + '\n친구가 시간을 고르면 바로 알려드릴게요.');
          }
        } catch (err) {
          showToast('공유 링크 생성 실패: ' + err.message);
        }
      });
    }

    var timeboxBtn = document.getElementById('btn-auto-timebox');
    if (timeboxBtn) {
      timeboxBtn.addEventListener('click', async function () {
        var taskTitle = window.prompt('공강·빈 시간에 넣을 할 일을 적어주세요', '집중 과제 · 복습');
        if (!taskTitle) return;
        try {
          var tr = await apiPost('/api/schedule/timebox', { title: taskTitle, duration_min: 60 });
          if (tr && tr.state) {
            state = tr.state;
            renderAll();
          }
          showToast('빈 시간(' + (tr.slot || '') + ')에 배치했어요!');
        } catch (err) {
          showToast('배치 실패: ' + err.message);
        }
      });
    }

    var userResetBtn = document.getElementById('btn-user-reset');
    if (userResetBtn) {
      userResetBtn.addEventListener('click', async function () {
        await apiPost('/api/reset', { empty: true });
        updateOrbBadge(0);
        switchNav('schedule');
        showToast('일정과 대화를 모두 비웠습니다.');
      });
    }
  }

  var naverSdkPromise = null;
  function ensureNaverMapsSdk(clientId) {
    if (window.naver && window.naver.maps) return Promise.resolve(true);
    if (!clientId) return Promise.resolve(false);
    if (naverSdkPromise) return naverSdkPromise;
    naverSdkPromise = new Promise(function (resolve) {
      var s = document.createElement('script');
      s.src = 'https://oapi.map.naver.com/openapi/v3/maps.js?ncpKeyId=' + encodeURIComponent(clientId);
      s.async = true;
      s.onload = function () {
        var ok = !!(window.naver && window.naver.maps);
        if (!ok) naverSdkPromise = null;
        resolve(ok);
      };
      s.onerror = function () {
        naverSdkPromise = null;
        resolve(false);
      };
      document.head.appendChild(s);
    });
    return naverSdkPromise;
  }

  function preloadNaverMapsSdk() {
    if (naverPreloadStarted) return;
    if (!state) return;
    var clientId = state.ncp_client_id || 'oy5wk5z3up';
    window.__pulserouteNcpId = clientId;
    window.ensureNaverMapsSdk = ensureNaverMapsSdk;
    if (!clientId) return;
    naverPreloadStarted = true;
    ensureNaverMapsSdk(clientId);
  }

  var naverModalInstance = null;
  var naverModalCompare = null;
  var naverModalActiveMode = 'transit';

  function closeNaverGlassModal() {
    var backdrop = document.getElementById('naver-map-modal-backdrop');
    if (!backdrop) return;
    backdrop.classList.remove('is-open');
    setTimeout(function () {
      if (!backdrop.classList.contains('is-open')) backdrop.classList.add('hidden');
    }, 260);
  }

  window.renderNaverMapInto = async function (mapHost, routeObj, modeKey, activeStepIdx, isPreview) {
    if (!mapHost || !routeObj) return;
    if (mapHost._segAnimTimer) {
      clearInterval(mapHost._segAnimTimer);
      mapHost._segAnimTimer = null;
    }
    // Only the newest render call may touch this host; a slow preview must
    // never overwrite a route response that arrived later.
    var renderSeq = (mapHost._renderSeq || 0) + 1;
    mapHost._renderSeq = renderSeq;
    var ncpId = (state && state.ncp_client_id) || 'oy5wk5z3up';
    var sdkOk = await ensureNaverMapsSdk(ncpId);
    if (!sdkOk || !window.naver || !window.naver.maps) {
      if (!mapHost._naverMap) {
        mapHost.innerHTML = '<div class="route-map-loading is-error">지도를 불러오지 못했어요</div>';
      }
      return;
    }
    if (renderSeq !== mapHost._renderSeq) return;

    var oCoord = routeObj.origin_coord || { lat: 36.8332, lng: 127.1489 };
    var dCoord = routeObj.dest_coord || { lat: 36.8195, lng: 127.1563 };
    var center = new window.naver.maps.LatLng((oCoord.lat + dCoord.lat) / 2, (oCoord.lng + dCoord.lng) / 2);

    var oldOverlays = mapHost._naverOverlays || [];
    oldOverlays.forEach(function (overlay) {
      try { overlay.setMap(null); } catch (_e) {}
    });
    var overlays = [];
    mapHost._naverOverlays = overlays;
    function addPolyline(opts) {
      var overlay = new window.naver.maps.Polyline(opts);
      overlays.push(overlay);
      return overlay;
    }
    function addMarker(opts) {
      var overlay = new window.naver.maps.Marker(opts);
      overlays.push(overlay);
      return overlay;
    }

    var map = mapHost._naverMap;
    if (!map) {
      mapHost.innerHTML = '';
      map = new window.naver.maps.Map(mapHost, {
        center: center,
        zoom: 13,
        zoomControl: false,
        mapDataControl: false,
        scaleControl: false,
        logoControlOptions: { position: window.naver.maps.Position.BOTTOM_LEFT }
      });
      mapHost._naverMap = map;
    } else if (typeof map.setOptions === 'function') {
      map.setOptions({ center: center, zoom: 13 });
    } else {
      if (typeof map.setCenter === 'function') map.setCenter(center);
      if (typeof map.setZoom === 'function') map.setZoom(13);
    }

    var bounds = new window.naver.maps.LatLngBounds(
      new window.naver.maps.LatLng(Math.min(oCoord.lat, dCoord.lat), Math.min(oCoord.lng, dCoord.lng)),
      new window.naver.maps.LatLng(Math.max(oCoord.lat, dCoord.lat), Math.max(oCoord.lng, dCoord.lng))
    );

    var pathCoords = (Array.isArray(routeObj.path) && routeObj.path.length >= 2)
      ? routeObj.path.map(function (pt) {
          var ll = new window.naver.maps.LatLng(pt[0], pt[1]);
          bounds.extend(ll);
          return ll;
        })
      : [
          new window.naver.maps.LatLng(oCoord.lat, oCoord.lng),
          new window.naver.maps.LatLng(dCoord.lat, dCoord.lng)
        ];

    var hasSegHighlight = typeof activeStepIdx === 'number' && activeStepIdx >= 0 && pathCoords.length >= 3;

    // Naver Map style outer white casing + vivid inner route line
    addPolyline({
      map: map,
      path: pathCoords,
      strokeColor: '#FFFFFF',
      strokeWeight: 9,
      strokeOpacity: hasSegHighlight ? 0.55 : 0.95,
      strokeLineCap: 'round',
      strokeLineJoin: 'round'
    });

    addPolyline({
      map: map,
      path: pathCoords,
      strokeColor: isPreview ? '#8A94A6' : (modeKey === 'taxi' ? '#FF5A36' : modeKey === 'walk' ? '#1A73E8' : '#03C75A'),
      strokeWeight: isPreview ? 4 : 5.5,
      strokeOpacity: hasSegHighlight ? 0.35 : (isPreview ? 0.72 : 0.98),
      strokeStyle: (isPreview || modeKey === 'walk') ? 'shortdash' : 'solid',
      strokeLineCap: 'round',
      strokeLineJoin: 'round'
    });

    if (hasSegHighlight) {
      var gs = Array.isArray(routeObj.guide_steps) ? routeObj.guide_steps : [];
      var sIdx = 0;
      var eIdx = pathCoords.length - 1;
      if (gs[activeStepIdx] && typeof gs[activeStepIdx].point_index === 'number' && gs[activeStepIdx].point_index > 0) {
        sIdx = Math.min(pathCoords.length - 2, Math.max(0, gs[activeStepIdx].point_index));
        eIdx = (gs[activeStepIdx + 1] && gs[activeStepIdx + 1].point_index > sIdx)
          ? Math.min(pathCoords.length - 1, gs[activeStepIdx + 1].point_index)
          : Math.min(pathCoords.length - 1, sIdx + Math.max(4, Math.round(pathCoords.length / Math.max(2, gs.length))));
      } else {
        var totalSteps = Math.max(1, gs.length);
        sIdx = Math.floor((activeStepIdx / totalSteps) * (pathCoords.length - 1));
        eIdx = Math.min(pathCoords.length - 1, Math.max(sIdx + 2, Math.ceil(((activeStepIdx + 1) / totalSteps) * (pathCoords.length - 1))));
      }
      var segCoords = pathCoords.slice(sIdx, eIdx + 1);
      if (segCoords.length >= 2) {
        var glowHalo = addPolyline({
          map: map,
          path: segCoords,
          strokeColor: '#FF6B00',
          strokeWeight: 16,
          strokeOpacity: 0.42,
          strokeLineCap: 'round',
          strokeLineJoin: 'round',
          zIndex: 105
        });
        var glowCore = addPolyline({
          map: map,
          path: segCoords,
          strokeColor: '#FF3B30',
          strokeWeight: 6.5,
          strokeOpacity: 1.0,
          strokeLineCap: 'round',
          strokeLineJoin: 'round',
          zIndex: 110
        });
        var segBounds = new window.naver.maps.LatLngBounds(segCoords[0], segCoords[0]);
        segCoords.forEach(function (pt) { segBounds.extend(pt); });
        map.fitBounds(segBounds, { top: 44, right: 44, bottom: 36, left: 44 });

        var pulseTick = 0;
        mapHost._segAnimTimer = setInterval(function () {
          if (!document.body.contains(mapHost)) {
            clearInterval(mapHost._segAnimTimer);
            mapHost._segAnimTimer = null;
            return;
          }
          if (document.visibilityState !== 'visible') return;
          pulseTick += 0.65;
          var w = 13 + Math.sin(pulseTick) * 4;
          var op = 0.28 + (Math.sin(pulseTick) + 1) * 0.14;
          glowHalo.setOptions({ strokeWeight: w, strokeOpacity: op });
          glowCore.setOptions({ strokeColor: (Math.sin(pulseTick) > 0 ? '#FF3B30' : '#FF8A00') });
        }, 260);
      }
    }

    var userLoc = (state && state.user_location && typeof state.user_location.lat === 'number' && typeof state.user_location.lng === 'number')
      ? state.user_location
      : null;

    if (userLoc) {
      var myLatLng = new window.naver.maps.LatLng(userLoc.lat, userLoc.lng);
      bounds.extend(myLatLng);
      addMarker({
        map: map,
        position: myLatLng,
        zIndex: 120,
        icon: {
          content: '<div style="position:relative;display:flex;align-items:center;justify-content:center;width:22px;height:22px;"><span style="position:absolute;width:22px;height:22px;border-radius:50%;background:rgba(26,115,232,0.24);"></span><span style="width:12px;height:12px;border-radius:50%;background:#1A73E8;border:2.5px solid #fff;box-shadow:0 2px 6px rgba(26,115,232,0.5);"></span></div>',
          anchor: new window.naver.maps.Point(11, 11)
        }
      });
    }

    addMarker({
      map: map,
      position: new window.naver.maps.LatLng(oCoord.lat, oCoord.lng),
      icon: {
        content: '<div style="padding:3px 8px;border-radius:10px;background:#1A73E8;color:#fff;font-size:10.5px;font-weight:800;border:2px solid #fff;box-shadow:0 3px 8px rgba(0,0,0,0.28);white-space:nowrap;">내 위치 · 출발</div>',
        anchor: new window.naver.maps.Point(34, 24)
      }
    });

    addMarker({
      map: map,
      position: new window.naver.maps.LatLng(dCoord.lat, dCoord.lng),
      icon: {
        content: '<div style="padding:3px 8px;border-radius:10px;background:#FF4D4F;color:#fff;font-size:10.5px;font-weight:800;border:2px solid #fff;box-shadow:0 3px 8px rgba(0,0,0,0.28);white-space:nowrap;">도착</div>',
        anchor: new window.naver.maps.Point(20, 12)
      }
    });

    if (!hasSegHighlight) {
      map.fitBounds(bounds, { top: 34, right: 24, bottom: 22, left: 24 });
    }
  };

  function renderNaverModalRoute(routeObj) {
    if (!routeObj) return;
    var distChip = document.getElementById('naver-modal-dist-chip');
    var detailEl = document.getElementById('naver-modal-detail');
    var mins = Number(routeObj.duration_minutes) || 0;
    var dist = Number(routeObj.distance_km || 0).toFixed(1);
    if (distChip) distChip.textContent = mins + '분 · ' + dist + 'km';

    if (detailEl) {
      var fare = Number(routeObj.taxi_fare || 0);
      var guide = (Array.isArray(routeObj.guide_steps) && routeObj.guide_steps[0]) ? routeObj.guide_steps[0].instructions : '';
      if (naverModalActiveMode === 'taxi' && fare > 0) {
        detailEl.textContent = '예상 택시비 약 ' + fare.toLocaleString() + '원' + (guide ? ' · ' + guide : '');
      } else if (naverModalActiveMode === 'walk') {
        detailEl.textContent = '도보 약 ' + mins + '분 (' + dist + 'km) · 건강 산책 코스';
      } else {
        detailEl.textContent = '대중교통 약 ' + mins + '분' + (fare > 0 ? ' (택시 시 약 ' + fare.toLocaleString() + '원)' : '') + (guide ? ' · ' + guide : '');
      }
    }

    var mapHost = document.getElementById('naver-dynamic-map');
    if (!mapHost || !window.naver || !window.naver.maps) return;

    var oCoord = routeObj.origin_coord || { lat: 36.8332, lng: 127.1489 };
    var dCoord = routeObj.dest_coord || { lat: 36.8195, lng: 127.1563 };
    var center = new window.naver.maps.LatLng((oCoord.lat + dCoord.lat) / 2, (oCoord.lng + dCoord.lng) / 2);

    mapHost.innerHTML = '';
    naverModalInstance = new window.naver.maps.Map(mapHost, {
      center: center,
      zoom: 13,
      zoomControl: false,
      mapDataControl: false,
      scaleControl: false,
      logoControlOptions: { position: window.naver.maps.Position.BOTTOM_LEFT }
    });

    var bounds = new window.naver.maps.LatLngBounds(
      new window.naver.maps.LatLng(Math.min(oCoord.lat, dCoord.lat), Math.min(oCoord.lng, dCoord.lng)),
      new window.naver.maps.LatLng(Math.max(oCoord.lat, dCoord.lat), Math.max(oCoord.lng, dCoord.lng))
    );

    var pathCoords = (Array.isArray(routeObj.path) && routeObj.path.length >= 2)
      ? routeObj.path.map(function (pt) {
          var ll = new window.naver.maps.LatLng(pt[0], pt[1]);
          bounds.extend(ll);
          return ll;
        })
      : [
          new window.naver.maps.LatLng(oCoord.lat, oCoord.lng),
          new window.naver.maps.LatLng(dCoord.lat, dCoord.lng)
        ];

    new window.naver.maps.Polyline({
      map: naverModalInstance,
      path: pathCoords,
      strokeColor: naverModalActiveMode === 'taxi' ? '#FF5A36' : naverModalActiveMode === 'walk' ? '#2563EB' : '#03C75A',
      strokeWeight: 5,
      strokeOpacity: 0.92,
      strokeStyle: naverModalActiveMode === 'walk' ? 'shortdash' : 'solid'
    });

    new window.naver.maps.Marker({
      map: naverModalInstance,
      position: new window.naver.maps.LatLng(oCoord.lat, oCoord.lng),
      icon: {
        content: '<div style="width:14px;height:14px;border-radius:50%;background:#2563EB;border:2.5px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,0.3);"></div>',
        anchor: new window.naver.maps.Point(7, 7)
      }
    });

    new window.naver.maps.Marker({
      map: naverModalInstance,
      position: new window.naver.maps.LatLng(dCoord.lat, dCoord.lng),
      icon: {
        content: '<div style="width:16px;height:16px;border-radius:50%;background:#FF5A36;border:2.5px solid #fff;box-shadow:0 2px 8px rgba(0,0,0,0.35);"></div>',
        anchor: new window.naver.maps.Point(8, 8)
      }
    });

    naverModalInstance.fitBounds(bounds, { top: 38, right: 30, bottom: 26, left: 30 });
  }

  window.openNaverGlassModal = async function (routeInfo) {
    var backdrop = document.getElementById('naver-map-modal-backdrop');
    if (!backdrop) return;
    var r = routeInfo || {};
    var origin = r.origin || (state && state.user_location && state.user_location.label) || '현재 위치';
    var dest = r.destination || '신부동 터미널';
    naverModalActiveMode = (r.mode === 'TAXI') ? 'taxi' : (r.mode === 'WALK') ? 'walk' : 'transit';

    var titleEl = document.getElementById('naver-modal-title');
    var originChip = document.getElementById('naver-modal-origin-chip');
    if (titleEl) titleEl.textContent = origin + ' → ' + dest;
    if (originChip) originChip.textContent = origin;

    backdrop.classList.remove('hidden');
    requestAnimationFrame(function () { backdrop.classList.add('is-open'); });

    var ncpId = (state && state.ncp_client_id) || 'oy5wk5z3up';
    var sdkOk = await ensureNaverMapsSdk(ncpId);
    if (!sdkOk) {
      var mapHost = document.getElementById('naver-dynamic-map');
      if (mapHost) mapHost.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;font-size:12px;color:#5A534A;">네이버 지도를 불러오지 못했어요.</div>';
    }

    naverModalCompare = { transit: r, taxi: r, walk: r };
    renderNaverModalRoute(r);

    try {
      var cmpUrl = '/api/route/compare?destination=' + encodeURIComponent(dest) + '&origin=' + encodeURIComponent(origin);
      var cmp = await apiGet(cmpUrl);
      if (cmp && cmp.transit) {
        naverModalCompare = cmp;
        document.querySelectorAll('#naver-modal-modes .naver-mode-btn').forEach(function (btn) {
          var m = btn.getAttribute('data-naver-mode');
          var span = btn.querySelector('span');
          if (span && cmp[m]) span.textContent = cmp[m].duration_minutes + '분';
          btn.classList.toggle('is-active', m === naverModalActiveMode);
        });
        renderNaverModalRoute(cmp[naverModalActiveMode] || r);
      }
    } catch (_e) {}

    var closeBtn = document.getElementById('btn-close-naver-modal');
    if (closeBtn) closeBtn.onclick = closeNaverGlassModal;
    backdrop.onclick = function (e) { if (e.target === backdrop) closeNaverGlassModal(); };

    document.querySelectorAll('#naver-modal-modes .naver-mode-btn').forEach(function (btn) {
      btn.onclick = function () {
        naverModalActiveMode = btn.getAttribute('data-naver-mode') || 'transit';
        document.querySelectorAll('#naver-modal-modes .naver-mode-btn').forEach(function (b) {
          b.classList.toggle('is-active', b === btn);
        });
        if (naverModalCompare && naverModalCompare[naverModalActiveMode]) {
          renderNaverModalRoute(naverModalCompare[naverModalActiveMode]);
        }
      };
    });

    var openBtn = document.getElementById('btn-naver-modal-open');
    if (openBtn) {
      openBtn.onclick = function () {
        var cur = (naverModalCompare && naverModalCompare[naverModalActiveMode]) || r;
        var dc = cur.dest_coord || {};
        openInNaverMap(dest, dc.lat, dc.lng);
      };
    }

    var applyBtn = document.getElementById('btn-naver-modal-apply');
    if (applyBtn) {
      applyBtn.onclick = function () {
        if (naverModalActiveMode === 'taxi' || naverModalActiveMode === 'transit') {
          var pref = naverModalActiveMode === 'taxi' ? 'TAXI_ALLOWED' : 'TRANSIT';
          saveUserSettings({ preferred_transport: pref });
        }
        closeNaverGlassModal();
      };
    }
  };

  document.addEventListener('DOMContentLoaded', init);
})();
