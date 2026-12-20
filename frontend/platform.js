(function () {
  'use strict';

  var AUTH_TOKEN_KEY = 'haru_auth_token';
  var PUSH_MAP_KEY = 'haru_push_tokens_v1';

  var hooks = {
    onToast: function () {},
    onStateSnapshot: function () {},
    onNavigate: function () {},
    getSelectedDate: function () { return localDateStr(new Date()); },
    isLoggedIn: function () { return false; }
  };

  var cachedPacks = [];
  var activePluginsMode = 'plugins';
  var activeTeamId = null;
  var activeTeamDetail = null;
  var activeTeamAvail = null;
  var activeAvailDate = null;
  var teamsLoading = false;

  function localDateStr(d) {
    var dt = d || new Date();
    var y = dt.getFullYear();
    var m = String(dt.getMonth() + 1).padStart(2, '0');
    var day = String(dt.getDate()).padStart(2, '0');
    return y + '-' + m + '-' + day;
  }

  function addDaysStr(dateStr, days) {
    var dt = new Date(dateStr + 'T00:00:00');
    dt.setDate(dt.getDate() + days);
    return localDateStr(dt);
  }

  function esc(val) {
    return String(val == null ? '' : val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function toast(msg) {
    if (typeof hooks.onToast === 'function') hooks.onToast(msg);
  }

  function getToken() {
    try { return localStorage.getItem(AUTH_TOKEN_KEY) || ''; } catch (_e) { return ''; }
  }

  async function req(url, opts) {
    var nextOpts = Object.assign({}, opts || {});
    var headers = new Headers(nextOpts.headers || {});
    var tok = getToken();
    if (tok && !headers.has('Authorization')) {
      headers.set('Authorization', 'Bearer ' + tok);
    }
    if (nextOpts.body && typeof nextOpts.body === 'object' && !(nextOpts.body instanceof FormData)) {
      if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
      nextOpts.body = JSON.stringify(nextOpts.body);
    }
    nextOpts.headers = headers;
    var res = await fetch(url, nextOpts);
    var data = null;
    try { data = await res.json(); } catch (_e) { data = null; }
    if (!res.ok) {
      var err = new Error((data && (typeof data.detail === 'string' ? data.detail : (data.detail && data.detail.message))) || ('HTTP ' + res.status));
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function formatShortTime(iso) {
    var s = String(iso || '');
    if (s.length >= 16) return s.slice(5, 10) + ' ' + s.slice(11, 16);
    return s;
  }

  /* =========================================================
     1. Agent Alerts (Proactive Inbox Strip)
     ========================================================= */
  var ALERT_KIND_META = {
    WEATHER_ADVISORY: { label: '날씨', cls: 'is-amber' },
    TRANSIT_DISRUPTION: { label: '교통', cls: 'is-signal' },
    TEAM_UPDATE: { label: '팀', cls: 'is-cobalt' },
    EXPENSE_SPLIT: { label: '정산', cls: 'is-green' },
    PACK_ALERT: { label: '에이전트', cls: 'is-ink' }
  };

  async function refreshAgentAlerts() {
    var strip = document.getElementById('agent-alerts-strip');
    if (!strip) return;
    try {
      var res = await req('/api/agent-alerts?limit=10');
      var alerts = (res && Array.isArray(res.alerts)) ? res.alerts : [];
      if (!alerts.length) {
        strip.innerHTML = '';
        strip.classList.add('hidden');
        return;
      }
      strip.classList.remove('hidden');
      strip.innerHTML = alerts.slice(0, 4).map(function (al) {
        var meta = ALERT_KIND_META[al.kind] || { label: al.kind || '알림', cls: 'is-ink' };
        return (
          '<div class="agent-alert-card" data-agent-alert-id="' + esc(al.id) + '">' +
            '<div class="agent-alert-main">' +
              '<div class="agent-alert-top">' +
                '<span class="agent-alert-badge ' + meta.cls + '">' + esc(meta.label) + '</span>' +
                '<strong class="agent-alert-title">' + esc(al.title || '알림') + '</strong>' +
                '<span class="agent-alert-time mono">' + esc(formatShortTime(al.created_at)) + '</span>' +
              '</div>' +
              (al.body ? '<div class="agent-alert-body">' + esc(al.body) + '</div>' : '') +
            '</div>' +
            '<button type="button" class="agent-alert-ack-btn" data-ack-alert="' + esc(al.id) + '">확인</button>' +
          '</div>'
        );
      }).join('');

      strip.querySelectorAll('[data-ack-alert]').forEach(function (btn) {
        btn.addEventListener('click', async function () {
          var id = btn.getAttribute('data-ack-alert');
          btn.disabled = true;
          try {
            await req('/api/agent-alerts/' + encodeURIComponent(id) + '/ack', { method: 'POST', body: {} });
            await refreshAgentAlerts();
            refreshMetrics();
          } catch (err) {
            btn.disabled = false;
            toast('알림 확인 실패: ' + err.message);
          }
        });
      });
    } catch (_e) {
      strip.innerHTML = '';
      strip.classList.add('hidden');
    }
  }

  /* =========================================================
     2. External Signals (Weather / Transit)
     ========================================================= */
  async function refreshSignalsStatus() {
    var settingsLbl = document.getElementById('settings-signals-label');
    var routeLbl = document.getElementById('route-signal-label');
    var routeDot = document.getElementById('route-signal-dot');
    try {
      var res = await req('/api/signals/status');
      var st = (res && res.state) || {};
      var interval = (res && res.interval_minutes) || 30;
      var lastAt = st.last_checked_at || (st.weather && st.weather.checked_at) || '';
      var weatherSummary = (st.weather && (st.weather.summary || st.weather.condition)) || '';
      if (settingsLbl) {
        settingsLbl.textContent = lastAt
          ? ('최근 ' + formatShortTime(lastAt) + (weatherSummary ? ' · ' + weatherSummary : '') + ' (' + interval + '분 주기)')
          : ('대기 중 (' + interval + '분 주기)');
      }
      if (routeLbl) {
        routeLbl.textContent = weatherSummary ? ('신호 · ' + weatherSummary) : '신호 점검';
      }
      if (routeDot) {
        routeDot.classList.toggle('is-active', Boolean(lastAt));
      }
    } catch (_e) {
      if (settingsLbl) settingsLbl.textContent = '상태를 불러오지 못했어요';
    }
  }

  async function triggerSignalsRefresh(btn) {
    if (btn) btn.disabled = true;
    try {
      var res = await req('/api/signals/refresh', { method: 'POST', body: { force: true } });
      await refreshSignalsStatus();
      await refreshAgentAlerts();
      if (res && res.processed && res.processed.state) {
        hooks.onStateSnapshot(res.processed.state, 'signals');
      }
      var wEnq = res && res.result && res.result.weather && res.result.weather.enqueued;
      var tEnq = res && res.result && res.result.transit && res.result.transit.enqueued;
      toast((wEnq || tEnq) ? '새 날씨/교통 신호를 감지해 반영했어요.' : '날씨·교통 신호를 최신으로 점검했어요.');
    } catch (err) {
      toast('외부 신호 새로고침 실패: ' + err.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /* =========================================================
     3. Calendar (.ics) Two-Way Sync
     ========================================================= */
  async function exportIcs() {
    var btn = document.getElementById('btn-ics-export');
    if (btn) btn.disabled = true;
    try {
      var headers = {};
      var tok = getToken();
      if (tok) headers.Authorization = 'Bearer ' + tok;
      var res = await fetch('/api/calendar/export.ics', { headers: headers });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      var blob = await res.blob();
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url;
      a.download = 'haru-schedule.ics';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
      toast('haru-schedule.ics 파일을 내보냈어요.');
    } catch (err) {
      toast('캘린더 내보내기 실패: ' + err.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function importIcs() {
    var urlEl = document.getElementById('input-ics-url');
    var textEl = document.getElementById('input-ics-text');
    var resEl = document.getElementById('ics-import-result');
    var btn = document.getElementById('btn-ics-import');
    var icsUrl = (urlEl && urlEl.value || '').trim();
    var icsText = (textEl && textEl.value || '').trim();
    if (!icsUrl && !icsText) {
      toast('.ics 주소 또는 텍스트/파일을 입력해 주세요.');
      return;
    }
    if (btn) btn.disabled = true;
    try {
      var payload = icsText ? { ics_text: icsText, source: 'ics-manual' } : { ics_url: icsUrl, source: 'ics-url' };
      var data = await req('/api/calendar/import', { method: 'POST', body: payload });
      if (data && data.state) {
        hooks.onStateSnapshot(data.state, 'ics_import');
      }
      var summary = '생성 ' + (data.created || 0) + ' · 수정 ' + (data.updated || 0) + ' · 삭제 ' + (data.deleted || 0) + ' · 건너뜀 ' + (data.skipped || 0);
      if (resEl) {
        resEl.textContent = '동기화 완료: ' + summary;
        resEl.classList.remove('hidden');
      }
      toast('캘린더 가져오기 완료 (' + summary + ')');
    } catch (err) {
      if (resEl) {
        resEl.textContent = '오류: ' + err.message;
        resEl.classList.remove('hidden');
      }
      toast('캘린더 가져오기 실패: ' + err.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /* =========================================================
     4. Push Delivery
     ========================================================= */
  function loadPushMap() {
    try { return JSON.parse(localStorage.getItem(PUSH_MAP_KEY) || '{}') || {}; } catch (_e) { return {}; }
  }

  function savePushMap(map) {
    try { localStorage.setItem(PUSH_MAP_KEY, JSON.stringify(map)); } catch (_e) {}
  }

  async function refreshPushStatus() {
    var badge = document.getElementById('push-relay-badge');
    var listEl = document.getElementById('push-tokens-list');
    if (!badge || !listEl) return;
    try {
      var res = await req('/api/push/status');
      var configured = Boolean(res && res.relay_configured);
      badge.textContent = configured ? '릴레이 연결됨' : '폴링 모드';
      badge.classList.toggle('is-ok', configured);
      var tokens = (res && Array.isArray(res.tokens)) ? res.tokens : [];
      if (!tokens.length) {
        listEl.innerHTML = '<div class="platform-empty-inline">등록된 푸시 기기가 없어요.</div>';
        return;
      }
      var localMap = loadPushMap();
      listEl.innerHTML = tokens.map(function (t) {
        var masked = t.token || '';
        var raw = localMap[masked] || '';
        return (
          '<div class="push-token-row">' +
            '<span class="push-platform-tag">' + esc(t.platform || 'web') + '</span>' +
            '<span class="push-token-val mono">' + esc(masked) + '</span>' +
            (raw
              ? '<button type="button" class="mini-copy-btn is-danger-ghost" data-push-del="' + esc(raw) + '" data-push-masked="' + esc(masked) + '">해제</button>'
              : '<span class="platform-sub-note">다른 기기</span>') +
          '</div>'
        );
      }).join('');

      listEl.querySelectorAll('[data-push-del]').forEach(function (btn) {
        btn.addEventListener('click', async function () {
          var rawTok = btn.getAttribute('data-push-del');
          var masked = btn.getAttribute('data-push-masked');
          btn.disabled = true;
          try {
            await req('/api/push/register?token=' + encodeURIComponent(rawTok), { method: 'DELETE' });
            var map = loadPushMap();
            delete map[masked];
            savePushMap(map);
            await refreshPushStatus();
            toast('푸시 토큰을 해제했어요.');
          } catch (err) {
            btn.disabled = false;
            toast('토큰 해제 실패: ' + err.message);
          }
        });
      });
    } catch (_e) {
      badge.textContent = '확인 불가';
      listEl.innerHTML = '';
    }
  }

  async function registerPushToken() {
    var input = document.getElementById('input-push-token');
    var btn = document.getElementById('btn-push-register');
    var raw = (input && input.value || '').trim();
    if (!raw) {
      raw = 'web-' + Math.random().toString(36).slice(2, 10) + '-' + Date.now().toString(36);
    }
    if (btn) btn.disabled = true;
    try {
      var res = await req('/api/push/register', {
        method: 'POST',
        body: { token: raw, platform: 'web', endpoint: location.origin }
      });
      var masked = (res && res.token && res.token.token) || '';
      if (masked) {
        var map = loadPushMap();
        map[masked] = raw;
        savePushMap(map);
      }
      if (input) input.value = '';
      await refreshPushStatus();
      toast('푸시 토큰을 등록했어요.');
    } catch (err) {
      toast('푸시 등록 실패: ' + err.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function sendTestPush() {
    var btn = document.getElementById('btn-push-test');
    var resEl = document.getElementById('push-test-result');
    if (btn) btn.disabled = true;
    try {
      var res = await req('/api/push/test', {
        method: 'POST',
        body: { title: '하루 테스트 알림', body: '웹 콘솔에서 푸시 연결을 확인했어요.' }
      });
      var ok = res && (res.sent || res.delivered || res.ok);
      if (resEl) {
        resEl.textContent = (res && res.skipped_reason)
          ? ('건너뜀: ' + res.skipped_reason)
          : (ok ? '테스트 전송을 요청했어요.' : '응답 확인됨');
      }
      toast('테스트 푸시를 요청했어요.');
    } catch (err) {
      if (resEl) resEl.textContent = '오류: ' + err.message;
      toast('테스트 푸시 실패: ' + err.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /* =========================================================
     5. Observability Metrics
     ========================================================= */
  async function refreshMetrics() {
    var grid = document.getElementById('metrics-grid');
    var failBox = document.getElementById('metrics-failures');
    if (!grid) return;
    try {
      var res = await req('/api/metrics');
      var m = res && res.metrics;
      if (!m) return;
      var props = (m.decisions && m.decisions.proposals) || {};
      var actions = m.actions || {};
      var hooksM = m.hooks || {};
      var alertsM = m.alerts || {};

      var accRate = props.acceptance_rate == null ? '—' : (Math.round(props.acceptance_rate * 100) + '%');
      var undoRate = actions.auto_apply_undo_rate == null ? '—' : (Math.round(actions.auto_apply_undo_rate * 100) + '%');
      var avgLat = hooksM.avg_latency_seconds == null ? '—' : (hooksM.avg_latency_seconds + 's');
      var p95Lat = hooksM.p95_latency_seconds == null ? '—' : (hooksM.p95_latency_seconds + 's');

      grid.innerHTML =
        '<div class="metric-tile">' +
          '<div class="metric-label">제안 수락률</div>' +
          '<div class="metric-value mono">' + esc(accRate) + '</div>' +
          '<div class="metric-sub">승인 ' + esc(props.approved || 0) + ' / 결정 ' + esc(props.decided || 0) + '</div>' +
        '</div>' +
        '<div class="metric-tile">' +
          '<div class="metric-label">침묵 · 억제</div>' +
          '<div class="metric-value mono">' + esc((m.decisions && m.decisions.intervention_suppressed) || 0) + '건</div>' +
          '<div class="metric-sub">전체 판단 ' + esc((m.decisions && m.decisions.total) || 0) + '건</div>' +
        '</div>' +
        '<div class="metric-tile">' +
          '<div class="metric-label">되돌리기율</div>' +
          '<div class="metric-value mono">' + esc(undoRate) + '</div>' +
          '<div class="metric-sub">대기 제안 ' + esc(props.pending || 0) + '건</div>' +
        '</div>' +
        '<div class="metric-tile">' +
          '<div class="metric-label">처리 지연 (평균/p95)</div>' +
          '<div class="metric-value mono">' + esc(avgLat) + ' / ' + esc(p95Lat) + '</div>' +
          '<div class="metric-sub">재시도 ' + esc(hooksM.retried_events || 0) + ' · 미확인 알림 ' + esc(alertsM.unacknowledged || 0) + '</div>' +
        '</div>';

      var failures = Array.isArray(hooksM.recent_failures) ? hooksM.recent_failures : [];
      if (failBox) {
        if (!failures.length) {
          failBox.innerHTML = '';
          failBox.classList.add('hidden');
        } else {
          failBox.classList.remove('hidden');
          failBox.innerHTML = '<div class="metrics-fail-title">최근 훅 실패 (' + failures.length + ')</div>' +
            failures.map(function (f) {
              return '<div class="metrics-fail-row"><span class="mono">' + esc(f.event_type) + '</span><span>' + esc(f.error || '오류') + '</span></div>';
            }).join('');
        }
      }
    } catch (_e) {
      grid.innerHTML = '<div class="metrics-empty">지표를 불러오지 못했어요.</div>';
    }
  }

  /* =========================================================
     6. Agent Packs Platform
     ========================================================= */
  var PACK_DISPATCH_PRESETS = {
    'expense-split': {
      event_type: 'external.expense.split',
      payload: { merchant: '스타벅스', amount: 18000, people: 3 }
    },
    'weather-watch': {
      event_type: 'external.weather.alert',
      payload: { condition: 'rain', severity: 'moderate', message: '오후 6시 비 예보가 있어요' }
    },
    'transit-watch': {
      event_type: 'external.transit.alert',
      payload: { route: '천안 시내버스', delay_minutes: 15, message: '배차 지연이 감지되었어요' }
    },
    'team-coordination': {
      event_type: 'external.team.update',
      payload: { message: '팀 일정 조율 업데이트가 도착했어요' }
    }
  };

  function setPluginsMode(mode) {
    activePluginsMode = mode === 'packs' ? 'packs' : 'plugins';
    var pluginsList = document.getElementById('plugins-list');
    var packsList = document.getElementById('agent-packs-list');
    var titleEl = document.getElementById('plugins-view-title');
    var subEl = document.getElementById('plugins-view-sub');
    document.querySelectorAll('#plugins-mode-seg .seg-btn').forEach(function (b) {
      var on = b.getAttribute('data-plugins-mode') === activePluginsMode;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    if (activePluginsMode === 'packs') {
      if (pluginsList) pluginsList.classList.add('hidden');
      if (packsList) packsList.classList.remove('hidden');
      if (titleEl) titleEl.textContent = '에이전트 팩';
      if (subEl) subEl.textContent = '상황에 맞게 자동으로 동작하는 기능을 켜고 꺼요';
      loadAgentPacks();
    } else {
      if (packsList) packsList.classList.add('hidden');
      if (pluginsList) pluginsList.classList.remove('hidden');
      if (titleEl) titleEl.textContent = '플러그인';
      if (subEl) subEl.textContent = '하루가 일정·경로에 활용할 기능을 설치하고 관리해요';
    }
  }

  async function loadAgentPacks() {
    var host = document.getElementById('agent-packs-list');
    if (!host) return;
    if (!cachedPacks.length) {
      host.innerHTML = '<div class="platform-empty-card">에이전트 팩을 불러오는 중…</div>';
    }
    try {
      var res = await req('/api/agent-packs');
      cachedPacks = (res && Array.isArray(res.packs)) ? res.packs : [];
      renderAgentPacks();
    } catch (err) {
      host.innerHTML = '<div class="platform-empty-card">에이전트 팩을 불러오지 못했어요: ' + esc(err.message) + '</div>';
    }
  }

  var PACK_DOMAIN_LABELS = {
    schedule: '일정',
    finance: '정산',
    weather: '날씨',
    mobility: '이동',
    team: '팀',
    collaboration: '협업',
    core: '기본'
  };

  function renderAgentPacks() {
    var host = document.getElementById('agent-packs-list');
    if (!host) return;
    if (!cachedPacks.length) {
      host.innerHTML = '<div class="platform-empty-card">사용 가능한 에이전트 팩이 없어요.</div>';
      return;
    }
    host.innerHTML = cachedPacks.map(function (p) {
      var domainLabel = PACK_DOMAIN_LABELS[p.domain] || p.domain || '기본';
      return (
        '<div class="agent-pack-card" data-pack-card="' + esc(p.id) + '">' +
          '<div class="agent-pack-head">' +
            '<div class="agent-pack-info">' +
              '<div class="agent-pack-title-row">' +
                '<strong>' + esc(p.name || p.id) + '</strong>' +
                '<span class="agent-pack-domain">' + esc(domainLabel) + '</span>' +
              '</div>' +
              '<div class="agent-pack-desc">' + esc(p.description || '') + '</div>' +
            '</div>' +
            '<input type="checkbox" class="ios-switch" data-pack-toggle="' + esc(p.id) + '"' + (p.enabled ? ' checked' : '') + ' aria-label="' + esc(p.name || p.id) + ' 활성화" />' +
          '</div>' +
        '</div>'
      );
    }).join('');

    host.querySelectorAll('[data-pack-toggle]').forEach(function (sw) {
      sw.addEventListener('change', async function () {
        var pid = sw.getAttribute('data-pack-toggle');
        var nextVal = Boolean(sw.checked);
        try {
          var res = await req('/api/agent-packs/' + encodeURIComponent(pid), {
            method: 'PATCH',
            body: { enabled: nextVal }
          });
          if (res && Array.isArray(res.packs)) cachedPacks = res.packs;
          toast((nextVal ? '팩을 활성화했어요: ' : '팩을 비활성화했어요: ') + pid);
        } catch (err) {
          sw.checked = !nextVal;
          toast('팩 상태 변경 실패: ' + err.message);
        }
      });
    });

    host.querySelectorAll('[data-pack-expand]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var pid = btn.getAttribute('data-pack-expand');
        var box = document.getElementById('pack-dispatch-' + pid);
        if (box) box.classList.toggle('hidden');
      });
    });

    host.querySelectorAll('[data-pack-send]').forEach(function (btn) {
      btn.addEventListener('click', async function () {
        var pid = btn.getAttribute('data-pack-send');
        var evInput = host.querySelector('[data-pack-evtype="' + pid + '"]');
        var plInput = host.querySelector('[data-pack-payload="' + pid + '"]');
        var eventType = (evInput && evInput.value || '').trim();
        var payloadObj = {};
        try {
          payloadObj = JSON.parse((plInput && plInput.value) || '{}');
        } catch (_e) {
          toast('Payload JSON 형식을 확인해 주세요.');
          return;
        }
        btn.disabled = true;
        try {
          var res = await req('/api/agent-packs/' + encodeURIComponent(pid) + '/dispatch', {
            method: 'POST',
            body: { event_type: eventType, payload: payloadObj, sync: true }
          });
          await refreshAgentAlerts();
          if (res && res.result && res.result.state) {
            hooks.onStateSnapshot(res.result.state, 'pack_dispatch');
          }
          var st = (res && res.event && res.event.status) || '처리됨';
          toast('디스패치 완료 (' + st + ')');
        } catch (err) {
          toast('디스패치 실패: ' + err.message);
        } finally {
          btn.disabled = false;
        }
      });
    });
  }

  /* =========================================================
     7. Team Collaboration
     ========================================================= */
  async function loadTeamsList() {
    var body = document.getElementById('teams-body');
    if (!body) return;
    if (!getToken() && !hooks.isLoggedIn()) {
      renderTeamsLoggedOut(body);
      return;
    }
    teamsLoading = true;
    body.innerHTML = '<div class="platform-empty-card">팀 목록을 불러오는 중…</div>';
    try {
      var res = await req('/api/teams');
      var teams = (res && Array.isArray(res.teams)) ? res.teams : [];
      renderTeamsOverview(body, teams);
    } catch (err) {
      if (err.status === 401) {
        renderTeamsLoggedOut(body);
      } else {
        body.innerHTML = '<div class="platform-empty-card">팀 정보를 불러오지 못했어요: ' + esc(err.message) + '</div>';
      }
    } finally {
      teamsLoading = false;
    }
  }

  function renderTeamsLoggedOut(body) {
    body.innerHTML =
      '<div class="user-glass-card teams-gate-card">' +
        '<div class="teams-gate-title">로그인이 필요해요</div>' +
        '<p class="platform-sub-note">팀 일정 조율, 공통 빈 시간 확인, 멤버별 일정 확정은 로그인한 사용자만 이용할 수 있어요.</p>' +
        '<button type="button" class="btn-dark-cta full-width" id="btn-teams-goto-login">로그인하러 가기</button>' +
      '</div>';
    var loginBtn = document.getElementById('btn-teams-goto-login');
    if (loginBtn) {
      loginBtn.addEventListener('click', function () {
        hooks.onNavigate('user');
      });
    }
  }

  function renderTeamsOverview(body, teams) {
    var listHtml = teams.length
      ? teams.map(function (t) {
          return (
            '<div class="team-list-card" data-open-team="' + esc(t.id) + '">' +
              '<div class="team-list-main">' +
                '<div class="team-list-name">' + esc(t.name) + '</div>' +
                '<div class="team-list-meta">' + esc(t.member_count || 1) + '명 · ' + esc(t.role === 'owner' ? '방장' : '멤버') + ' · 코드 <span class="mono">' + esc(t.invite_code) + '</span></div>' +
              '</div>' +
              '<span class="team-open-arrow">→</span>' +
            '</div>'
          );
        }).join('')
      : '<div class="platform-empty-card">아직 참여한 팀이 없어요. 새 팀을 만들거나 초대 코드로 참여해 보세요.</div>';

    body.innerHTML =
      '<div class="user-glass-card teams-action-card">' +
        '<div class="settings-section-title">팀 만들기 / 참여하기</div>' +
        '<form class="teams-inline-form" id="form-team-create">' +
          '<input type="text" id="input-team-name" class="form-pill-input" placeholder="새 팀 이름 (예: 캡스톤 A조)" required maxlength="40" />' +
          '<button type="submit" class="btn-dark-cta sm">만들기</button>' +
        '</form>' +
        '<form class="teams-inline-form" id="form-team-join">' +
          '<input type="text" id="input-team-code" class="form-pill-input mono" placeholder="초대 코드 입력" required maxlength="24" />' +
          '<button type="submit" class="mini-copy-btn">참여</button>' +
        '</form>' +
      '</div>' +
      '<div class="teams-list-section">' + listHtml + '</div>';

    var createForm = document.getElementById('form-team-create');
    if (createForm) {
      createForm.addEventListener('submit', async function (e) {
        e.preventDefault();
        var name = (document.getElementById('input-team-name').value || '').trim();
        if (!name) return;
        try {
          var res = await req('/api/teams', { method: 'POST', body: { name: name } });
          toast('팀을 만들었어요!');
          if (res && res.team && res.team.id) {
            await openTeamDetail(res.team.id);
          } else {
            await loadTeamsList();
          }
        } catch (err) {
          toast('팀 생성 실패: ' + err.message);
        }
      });
    }

    var joinForm = document.getElementById('form-team-join');
    if (joinForm) {
      joinForm.addEventListener('submit', async function (e) {
        e.preventDefault();
        var code = (document.getElementById('input-team-code').value || '').trim();
        if (!code) return;
        try {
          var res = await req('/api/teams/join', { method: 'POST', body: { code: code } });
          toast('팀에 참여했어요!');
          if (res && res.team && res.team.id) {
            await openTeamDetail(res.team.id);
          } else {
            await loadTeamsList();
          }
        } catch (err) {
          toast('팀 참여 실패: ' + err.message);
        }
      });
    }

    body.querySelectorAll('[data-open-team]').forEach(function (card) {
      card.addEventListener('click', function () {
        openTeamDetail(card.getAttribute('data-open-team'));
      });
    });
  }

  async function openTeamDetail(teamId) {
    var body = document.getElementById('teams-body');
    if (!body) return;
    activeTeamId = teamId;
    body.innerHTML = '<div class="platform-empty-card">팀 일정과 빈 시간을 불러오는 중…</div>';
    try {
      var baseDate = hooks.getSelectedDate() || localDateStr(new Date());
      var endDate = addDaysStr(baseDate, 2);
      var results = await Promise.all([
        req('/api/teams/' + encodeURIComponent(teamId)),
        req('/api/teams/' + encodeURIComponent(teamId) + '/availability?date_from=' + encodeURIComponent(baseDate) + '&date_to=' + encodeURIComponent(endDate) + '&start_hour=10&end_hour=22&slot_minutes=60')
      ]);
      activeTeamDetail = results[0] && results[0].team;
      activeTeamAvail = results[1];
      var dayKeys = Object.keys((activeTeamAvail && activeTeamAvail.days) || {});
      if (!activeAvailDate || dayKeys.indexOf(activeAvailDate) === -1) {
        activeAvailDate = dayKeys[0] || baseDate;
      }
      renderTeamDetail(body);
    } catch (err) {
      if (err.status === 401) {
        renderTeamsLoggedOut(body);
      } else {
        body.innerHTML = '<div class="platform-empty-card">팀 상세 조회 실패: ' + esc(err.message) + '</div>';
      }
    }
  }

  function renderTeamDetail(body) {
    var team = activeTeamDetail;
    var avail = activeTeamAvail;
    if (!team) return;
    var members = Array.isArray(team.members) ? team.members : [];
    var proposals = Array.isArray(team.proposals) ? team.proposals : [];
    var daysMap = (avail && avail.days) || {};
    var dayKeys = Object.keys(daysMap);
    var curDay = daysMap[activeAvailDate] || { slots: [], common_slots: [] };

    var dayTabsHtml = dayKeys.map(function (d) {
      var label = d.slice(5).replace('-', '.');
      return '<button type="button" class="seg-btn' + (d === activeAvailDate ? ' is-active' : '') + '" data-avail-day="' + esc(d) + '">' + esc(label) + '</button>';
    }).join('');

    var slotsHtml = (curDay.slots || []).map(function (sl) {
      var busy = Array.isArray(sl.busy_members) ? sl.busy_members : [];
      var isFree = Boolean(sl.free);
      return (
        '<button type="button" class="team-slot-chip ' + (isFree ? 'is-free' : 'is-busy') + '" data-pick-slot="' + esc(activeAvailDate) + '|' + esc(sl.start) + '|' + esc(sl.end) + '">' +
          '<span class="mono">' + esc(sl.start) + '–' + esc(sl.end) + '</span>' +
          '<span class="team-slot-sub">' + (isFree ? '모두 비어있음' : (busy.length + '명 일정')) + '</span>' +
        '</button>'
      );
    }).join('');

    var proposalsHtml = proposals.length
      ? proposals.map(function (pr) {
          var isConfirmed = pr.status === 'CONFIRMED';
          return (
            '<div class="team-proposal-card" data-proposal-id="' + esc(pr.id) + '">' +
              '<div class="team-proposal-top">' +
                '<strong>' + esc(pr.title) + '</strong>' +
                '<span class="team-proposal-status ' + (isConfirmed ? 'is-confirmed' : 'is-pending') + '">' + (isConfirmed ? '확정됨' : '대기 중') + '</span>' +
              '</div>' +
              '<div class="team-proposal-meta mono">' + esc(pr.date) + ' · ' + esc(pr.start_time) + '–' + esc(pr.end_time) + (pr.location_name ? (' · ' + esc(pr.location_name)) : '') + '</div>' +
              '<div class="team-proposal-conflict hidden" id="proposal-conflict-' + esc(pr.id) + '"></div>' +
              (!isConfirmed
                ? '<div class="team-proposal-actions"><button type="button" class="btn-dark-cta sm" data-confirm-proposal="' + esc(pr.id) + '">모두의 일정에 확정</button></div>'
                : '') +
            '</div>'
          );
        }).join('')
      : '<div class="platform-empty-inline">아직 제안된 팀 일정이 없어요.</div>';

    body.innerHTML =
      '<div class="team-detail-topbar">' +
        '<button type="button" class="mini-copy-btn" id="btn-team-list-back">← 팀 목록</button>' +
        '<div class="team-detail-actions">' +
          '<button type="button" class="mini-copy-btn" id="btn-team-copy-code">코드 복사 (' + esc(team.invite_code) + ')</button>' +
          '<button type="button" class="mini-copy-btn is-danger-ghost" id="btn-team-leave">나가기</button>' +
        '</div>' +
      '</div>' +
      '<div class="user-glass-card">' +
        '<div class="team-detail-name">' + esc(team.name) + '</div>' +
        '<div class="team-members-row">' + members.map(function (m) {
          return '<span class="team-member-chip">' + esc(m.display_name || m.username || m.user_id) + (m.role === 'owner' ? ' · 방장' : '') + '</span>';
        }).join('') + '</div>' +
      '</div>' +
      '<div class="user-glass-card">' +
        '<div class="settings-card-head">' +
          '<div class="settings-section-title">공통 빈 시간</div>' +
          '<div class="seg-mini">' + dayTabsHtml + '</div>' +
        '</div>' +
        '<div class="platform-sub-note">개인 일정 제목은 비공개로 보호되며 빈 시간만 계산해요. 빈 시간을 누르면 아래 제안에 바로 채워져요.</div>' +
        '<div class="team-slots-grid">' + (slotsHtml || '<div class="platform-empty-inline">표시할 시간대가 없어요.</div>') + '</div>' +
      '</div>' +
      '<div class="user-glass-card">' +
        '<div class="settings-section-title">새 팀 일정 제안</div>' +
        '<form class="team-propose-form" id="form-team-propose">' +
          '<input type="text" id="team-prop-title" class="form-pill-input" placeholder="일정 제목 (예: 중간 발표 회의)" required maxlength="80" />' +
          '<div class="form-row-2">' +
            '<input type="date" id="team-prop-date" class="form-pill-input" value="' + esc(activeAvailDate) + '" required />' +
            '<input type="text" id="team-prop-loc" class="form-pill-input" placeholder="장소 (선택)" maxlength="80" />' +
          '</div>' +
          '<div class="form-row-2">' +
            '<input type="time" id="team-prop-start" class="form-pill-input" value="14:00" required />' +
            '<input type="time" id="team-prop-end" class="form-pill-input" value="15:00" required />' +
          '</div>' +
          '<button type="submit" class="btn-dark-cta full-width">일정 제안하기</button>' +
        '</form>' +
      '</div>' +
      '<div class="user-glass-card">' +
        '<div class="settings-section-title">제안된 팀 일정</div>' +
        '<div class="team-proposals-list">' + proposalsHtml + '</div>' +
      '</div>';

    var listBack = document.getElementById('btn-team-list-back');
    if (listBack) {
      listBack.addEventListener('click', function () {
        activeTeamId = null;
        loadTeamsList();
      });
    }

    var copyBtn = document.getElementById('btn-team-copy-code');
    if (copyBtn) {
      copyBtn.addEventListener('click', function () {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(team.invite_code || '').then(function () {
            toast('초대 코드를 복사했어요: ' + team.invite_code);
          }).catch(function () {});
        }
      });
    }

    var leaveBtn = document.getElementById('btn-team-leave');
    if (leaveBtn) {
      leaveBtn.addEventListener('click', async function () {
        if (!window.confirm('정말 이 팀에서 나갈까요?')) return;
        try {
          await req('/api/teams/' + encodeURIComponent(team.id) + '/leave', { method: 'POST', body: {} });
          activeTeamId = null;
          toast('팀에서 나왔어요.');
          await loadTeamsList();
        } catch (err) {
          toast('팀 나가기 실패: ' + err.message);
        }
      });
    }

    body.querySelectorAll('[data-avail-day]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        activeAvailDate = btn.getAttribute('data-avail-day');
        renderTeamDetail(body);
      });
    });

    body.querySelectorAll('[data-pick-slot]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var parts = (btn.getAttribute('data-pick-slot') || '').split('|');
        if (parts.length !== 3) return;
        var dEl = document.getElementById('team-prop-date');
        var sEl = document.getElementById('team-prop-start');
        var eEl = document.getElementById('team-prop-end');
        if (dEl) dEl.value = parts[0];
        if (sEl) sEl.value = parts[1];
        if (eEl) eEl.value = parts[2];
        toast(parts[0] + ' ' + parts[1] + '–' + parts[2] + ' 시간으로 채웠어요.');
      });
    });

    var propForm = document.getElementById('form-team-propose');
    if (propForm) {
      propForm.addEventListener('submit', async function (e) {
        e.preventDefault();
        var payload = {
          title: (document.getElementById('team-prop-title').value || '').trim(),
          date: document.getElementById('team-prop-date').value,
          start_time: document.getElementById('team-prop-start').value,
          end_time: document.getElementById('team-prop-end').value,
          location_name: (document.getElementById('team-prop-loc').value || '').trim()
        };
        try {
          var res = await req('/api/teams/' + encodeURIComponent(team.id) + '/propose', { method: 'POST', body: payload });
          var conflicts = (res && Array.isArray(res.conflicts)) ? res.conflicts : [];
          if (conflicts.length) {
            var names = conflicts.map(function (c) { return c.display_name || c.user_id; }).join(', ');
            toast('제안 등록됨 (충돌 멤버: ' + names + ')');
          } else {
            toast('팀 일정을 제안했어요.');
          }
          await openTeamDetail(team.id);
        } catch (err) {
          toast('일정 제안 실패: ' + err.message);
        }
      });
    }

    body.querySelectorAll('[data-confirm-proposal]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        confirmProposal(team.id, btn.getAttribute('data-confirm-proposal'), false, btn);
      });
    });
  }

  async function confirmProposal(teamId, proposalId, force, btn) {
    if (btn) btn.disabled = true;
    try {
      await req('/api/teams/' + encodeURIComponent(teamId) + '/proposals/' + encodeURIComponent(proposalId) + '/confirm', {
        method: 'POST',
        body: { force: Boolean(force) }
      });
      toast('팀 일정을 모두의 시간표에 확정했어요!');
      await openTeamDetail(teamId);
    } catch (err) {
      if (btn) btn.disabled = false;
      if (err.status === 409 && err.data && err.data.detail) {
        var box = document.getElementById('proposal-conflict-' + proposalId);
        var conflicts = Array.isArray(err.data.detail.conflicts) ? err.data.detail.conflicts : [];
        var names = conflicts.map(function (c) { return c.display_name || c.user_id; }).join(', ');
        if (box) {
          box.classList.remove('hidden');
          box.innerHTML =
            '<div>충돌 멤버: <strong>' + esc(names || '확인 필요') + '</strong></div>' +
            '<button type="button" class="mini-copy-btn is-danger-ghost" data-force-confirm="' + esc(proposalId) + '">충돌 무시하고 강제 확정</button>';
          var fBtn = box.querySelector('[data-force-confirm]');
          if (fBtn) {
            fBtn.addEventListener('click', function () {
              confirmProposal(teamId, proposalId, true, fBtn);
            });
          }
        }
      } else {
        toast('확정 실패: ' + err.message);
      }
    }
  }

  /* =========================================================
     Init & Public API
     ========================================================= */
  function bindStaticEvents() {
    var sigSettingsBtn = document.getElementById('btn-settings-signals-refresh');
    if (sigSettingsBtn) {
      sigSettingsBtn.addEventListener('click', function () { triggerSignalsRefresh(sigSettingsBtn); });
    }
    var sigRouteBtn = document.getElementById('btn-route-signals-refresh');
    if (sigRouteBtn) {
      sigRouteBtn.addEventListener('click', function () { triggerSignalsRefresh(sigRouteBtn); });
    }

    var icsExportBtn = document.getElementById('btn-ics-export');
    if (icsExportBtn) icsExportBtn.addEventListener('click', exportIcs);

    var icsImportBtn = document.getElementById('btn-ics-import');
    if (icsImportBtn) icsImportBtn.addEventListener('click', importIcs);

    var icsFileInput = document.getElementById('input-ics-file');
    if (icsFileInput) {
      icsFileInput.addEventListener('change', function () {
        var file = icsFileInput.files && icsFileInput.files[0];
        if (!file) return;
        var reader = new FileReader();
        reader.onload = function () {
          var textEl = document.getElementById('input-ics-text');
          if (textEl) textEl.value = String(reader.result || '');
          toast(file.name + ' 파일을 불러왔어요. 가져오기를 눌러 적용하세요.');
        };
        reader.readAsText(file);
      });
    }

    var pushRegBtn = document.getElementById('btn-push-register');
    if (pushRegBtn) pushRegBtn.addEventListener('click', registerPushToken);

    var pushTestBtn = document.getElementById('btn-push-test');
    if (pushTestBtn) pushTestBtn.addEventListener('click', sendTestPush);

    var metricsBtn = document.getElementById('btn-metrics-refresh');
    if (metricsBtn) metricsBtn.addEventListener('click', refreshMetrics);

    document.querySelectorAll('#plugins-mode-seg .seg-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        setPluginsMode(btn.getAttribute('data-plugins-mode'));
      });
    });

    var openTeamsBtn = document.getElementById('btn-open-teams');
    if (openTeamsBtn) {
      openTeamsBtn.addEventListener('click', function () {
        hooks.onNavigate('teams');
      });
    }
    var teamsBackBtn = document.getElementById('btn-teams-back');
    if (teamsBackBtn) {
      teamsBackBtn.addEventListener('click', function () {
        hooks.onNavigate('schedule');
      });
    }
  }

  window.HaruPlatform = {
    init: function (opts) {
      if (opts) {
        if (opts.onToast) hooks.onToast = opts.onToast;
        if (opts.onStateSnapshot) hooks.onStateSnapshot = opts.onStateSnapshot;
        if (opts.onNavigate) hooks.onNavigate = opts.onNavigate;
        if (opts.getSelectedDate) hooks.getSelectedDate = opts.getSelectedDate;
        if (opts.isLoggedIn) hooks.isLoggedIn = opts.isLoggedIn;
      }
      bindStaticEvents();
      refreshAgentAlerts();
      refreshSignalsStatus();
    },
    refreshAgentAlerts: refreshAgentAlerts,
    refreshSignalsStatus: refreshSignalsStatus,
    refreshUserPanels: function () {
      refreshSignalsStatus();
      refreshPushStatus();
      refreshMetrics();
    },
    refreshTeams: function () {
      if (activeTeamId) return openTeamDetail(activeTeamId);
      return loadTeamsList();
    },
    exportIcs: exportIcs,
    onPluginsViewShown: function () {
      if (activePluginsMode === 'packs') loadAgentPacks();
    }
  };
})();
