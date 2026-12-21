(function (global) {
  'use strict';

  var containerEl = null;
  var handlers = {};
  var isStreaming = false;
  var latestAppState = null;
  var lastStreamedOptions = null;
  var routeCompareCache = {};
  var routeCompareInflight = {};
  var lastRenderedChatSig = '';
  var hasRenderedOnce = false;

  function inferOptionsFromContent(text) {
    var txt = String(text || '');
    var boldMatches = [];
    var re = /\d+\.\s*\*\*([^*]+)\*\*/g;
    var m;
    while ((m = re.exec(txt)) !== null) {
      var candidate = m[1].split('—')[0].split('-')[0].trim();
      if (candidate && boldMatches.length < 3) boldMatches.push(candidate);
    }
    if (boldMatches.length >= 2) return boldMatches;
    var isQuestion = txt.indexOf('?') !== -1 || /(할까요|될까요|어때요|인가요|있나요)/.test(txt);
    if (!isQuestion) return [];
    if (/(오전|오후)/.test(txt) && /시/.test(txt)) {
      return ['오후가 맞아요', '오전이에요'];
    }
    if (/(확정|반영|이대로)/.test(txt)) {
      return ['응, 확정해줘', '시간만 바꿀래', '그대로 둘게'];
    }
    if (/(택시|대중교통|버스)/.test(txt)) {
      return ['대중교통으로 갈게', '택시 탈게'];
    }
    return [];
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (typeof text === 'string') node.textContent = text;
    return node;
  }

  function copyText(text) {
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).catch(function () {});
    }
    if (typeof handlers.onToast === 'function') {
      handlers.onToast('회신 초안을 복사했습니다.');
    }
  }

  function openScheduleDiffModal(decision) {
    if (!decision) return;
    var existing = document.getElementById('schedule-diff-modal');
    if (existing) existing.remove();

    var beforeAll = (decision.before_blocks || []).slice().sort(function (a, b) {
      return String(a.date || '').localeCompare(String(b.date || '')) || String(a.start_time || '').localeCompare(String(b.start_time || ''));
    });
    var afterAll = (decision.after_blocks || []).slice().sort(function (a, b) {
      return String(a.date || '').localeCompare(String(b.date || '')) || String(a.start_time || '').localeCompare(String(b.start_time || ''));
    });
    var beforeMap = {};
    beforeAll.forEach(function (b) { beforeMap[b.id] = b; });
    var afterMap = {};
    afterAll.forEach(function (b) { afterMap[b.id] = b; });

    var dateSet = {};
    beforeAll.concat(afterAll).forEach(function (b) {
      var d = b.date || String(b.start_time || '').slice(0, 10);
      if (d && d.length === 10) dateSet[d] = true;
    });
    var allDates = Object.keys(dateSet).sort();
    var selectedDiffDate = allDates.length > 1 ? 'ALL' : (allDates[0] || 'ALL');

    function fmtHm(iso) {
      var s = String(iso || '');
      return s.length >= 16 ? s.slice(11, 16) : s.slice(0, 5);
    }

    function fmtDayLabel(dStr) {
      if (dStr === 'ALL') return '전체 (' + allDates.length + '일)';
      var dt = new Date(dStr + 'T00:00:00');
      var wdays = ['일', '월', '화', '수', '목', '금', '토'];
      var wd = isNaN(dt.getTime()) ? '' : wdays[dt.getDay()];
      return dStr.slice(5).replace('-', '/') + (wd ? '(' + wd + ')' : '');
    }

    function renderCol(title, list, isAfter) {
      var col = el('div', 'schedule-diff-col');
      col.appendChild(el('div', 'schedule-diff-col-head', title));
      var body = el('div', 'schedule-diff-col-body');
      var filtered = list.filter(function (b) {
        if (selectedDiffDate === 'ALL') return true;
        var bd = b.date || String(b.start_time || '').slice(0, 10);
        return bd === selectedDiffDate;
      });
      if (!filtered.length) {
        body.appendChild(el('div', 'schedule-diff-empty', '일정 없음'));
      } else {
        filtered.forEach(function (blk) {
          var peer = isAfter ? beforeMap[blk.id] : afterMap[blk.id];
          var isAdded = isAfter && !peer;
          var isRemoved = !isAfter && !peer;
          var isChanged = peer && (peer.start_time !== blk.start_time || peer.end_time !== blk.end_time || peer.location_name !== blk.location_name);
          var cls = 'schedule-diff-slot';
          if (isAdded || (isAfter && isChanged)) cls += ' is-added';
          else if (isRemoved || (!isAfter && isChanged)) cls += ' is-removed';
          var slot = el('div', cls);
          var bd = blk.date || String(blk.start_time || '').slice(0, 10);
          var prefix = (selectedDiffDate === 'ALL' && allDates.length > 1 && bd) ? '[' + fmtDayLabel(bd) + '] ' : '';
          slot.appendChild(el('div', 'schedule-diff-time', prefix + fmtHm(blk.start_time) + ' – ' + fmtHm(blk.end_time)));
          slot.appendChild(el('div', 'schedule-diff-name', blk.title || '일정'));
          if (blk.location_name) {
            slot.appendChild(el('div', 'schedule-diff-loc', blk.location_name));
          }
          body.appendChild(slot);
        });
      }
      col.appendChild(body);
      return col;
    }

    var modal = el('div', 'schedule-diff-modal');
    modal.id = 'schedule-diff-modal';

    var header = el('div', 'schedule-diff-header');
    header.appendChild(el('div', 'schedule-diff-title', '시간표 변경 전체 비교'));
    var closeBtn = el('button', 'schedule-diff-close', '닫기');
    closeBtn.type = 'button';
    closeBtn.addEventListener('click', function () { modal.remove(); });
    header.appendChild(closeBtn);
    modal.appendChild(header);

    var dayBar = el('div', 'schedule-diff-days');
    var grid = el('div', 'schedule-diff-grid');

    function redrawDiff() {
      dayBar.innerHTML = '';
      if (allDates.length > 1) {
        dayBar.classList.remove('hidden');
        ['ALL'].concat(allDates).forEach(function (dKey) {
          var dBtn = el('button', 'schedule-diff-day-btn' + (selectedDiffDate === dKey ? ' is-active' : ''), fmtDayLabel(dKey));
          dBtn.type = 'button';
          dBtn.addEventListener('click', function () {
            selectedDiffDate = dKey;
            redrawDiff();
          });
          dayBar.appendChild(dBtn);
        });
      } else {
        dayBar.classList.add('hidden');
      }
      grid.innerHTML = '';
      grid.appendChild(renderCol('변경 전', beforeAll, false));
      grid.appendChild(renderCol('변경 후', afterAll, true));
    }

    modal.appendChild(dayBar);
    modal.appendChild(grid);
    redrawDiff();

    var footer = el('div', 'schedule-diff-footer');
    var cancelBtn = el('button', 'schedule-diff-btn is-cancel', '취소');
    cancelBtn.type = 'button';
    cancelBtn.addEventListener('click', function () { modal.remove(); });
    var confirmBtn = el('button', 'schedule-diff-btn is-confirm', '확정하기');
    confirmBtn.type = 'button';
    confirmBtn.addEventListener('click', function () {
      confirmBtn.disabled = true;
      confirmBtn.textContent = '반영 중...';
      if (typeof handlers.onApprove === 'function') {
        handlers.onApprove(decision.id);
      }
      modal.remove();
    });
    footer.appendChild(cancelBtn);
    footer.appendChild(confirmBtn);
    modal.appendChild(footer);

    document.body.appendChild(modal);
  }

  function buildDecisionCard(decision) {
    if (!decision) return null;
    if (!decision.reply_draft && !decision.requires_approval) return null;

    var card = el('div', 'chat-appt-card');

    var afterBlocks = decision.after_blocks || [];
    var beforeMap = {};
    (decision.before_blocks || []).forEach(function (b) { beforeMap[b.id] = b; });
    var changedRows = [];
    for (var i = 0; i < afterBlocks.length; i++) {
      var ab = afterBlocks[i];
      if (ab.flexibility === 'TRAVEL') continue;
      var bb = beforeMap[ab.id];
      var timeChanged = bb && bb.start_time !== ab.start_time;
      var locChanged = bb && bb.location_name !== ab.location_name;
      if (timeChanged || locChanged || !bb) {
        changedRows.push({ before: bb, after: ab, timeChanged: timeChanged, locChanged: locChanged });
      }
    }

    var dayNames = ['월', '화', '수', '목', '금', '토', '일'];
    function getKoreanWeekday(blk) {
      var dStr = (blk && (blk.date || String(blk.start_time || '').slice(0, 10))) || '';
      if (!dStr) return '월';
      var dt = new Date(dStr + 'T00:00:00');
      if (isNaN(dt.getTime())) return '월';
      var idx = (dt.getDay() + 6) % 7; // Monday=0 .. Sunday=6
      return dayNames[idx];
    }

    var activeCardDay = changedRows.length ? getKoreanWeekday(changedRows[0].after) : '월';
    var dayBar = el('div', 'chat-appt-days');
    var listEl = el('div', 'chat-appt-list');

    function renderCardDayRows() {
      dayBar.innerHTML = '';
      dayNames.forEach(function (dName) {
        var btn = el('button', 'chat-appt-day-pill' + (activeCardDay === dName ? ' is-active' : ''), dName);
        btn.type = 'button';
        btn.addEventListener('click', function () {
          activeCardDay = dName;
          renderCardDayRows();
        });
        dayBar.appendChild(btn);
      });
      listEl.innerHTML = '';
      var dayRows = changedRows.filter(function (row) {
        return getKoreanWeekday(row.after) === activeCardDay;
      });
      var toShow = dayRows.length ? dayRows : [];
      if (!toShow.length) {
        var emptyItem = el('div', 'chat-appt-item');
        emptyItem.appendChild(el('div', 'chat-appt-meta', activeCardDay + '요일 변경된 일정이 없어요.'));
        listEl.appendChild(emptyItem);
        return;
      }
      toShow.slice(0, 4).forEach(function (row) {
        var item = el('div', 'chat-appt-item');
        var main = el('div', 'chat-appt-item-main');
        main.appendChild(el('div', 'chat-appt-title', row.after.title));
        var timeTxt = row.timeChanged
          ? row.before.start_time.slice(11, 16) + ' → ' + row.after.start_time.slice(11, 16)
          : row.after.start_time.slice(11, 16) + '~' + row.after.end_time.slice(11, 16);
        var locTxt = row.locChanged
          ? row.before.location_name + ' → ' + row.after.location_name
          : row.after.location_name;
        main.appendChild(el('div', 'chat-appt-meta' + (row.timeChanged || row.locChanged ? ' is-changed' : ''), timeTxt + ' · ' + locTxt));
        item.appendChild(main);
        listEl.appendChild(item);
      });
    }

    card.appendChild(dayBar);
    if (changedRows.length > 0) {
      renderCardDayRows();
      card.appendChild(listEl);
    } else {
      dayNames.forEach(function (dName) {
        var btn = el('button', 'chat-appt-day-pill' + (activeCardDay === dName ? ' is-active' : ''), dName);
        btn.type = 'button';
        dayBar.appendChild(btn);
      });
    }

    if (decision.reply_draft) {
      var draftBox = el('div', 'inline-draft-box');
      draftBox.appendChild(el('span', '', decision.reply_draft));
      var copyBtn = el('button', 'mini-copy-btn', '복사');
      copyBtn.type = 'button';
      copyBtn.addEventListener('click', function () {
        copyText(decision.reply_draft);
      });
      var shareBtn = el('button', 'mini-copy-btn', '공유');
      shareBtn.type = 'button';
      shareBtn.addEventListener('click', function () {
        if (typeof handlers.onShare === 'function') {
          handlers.onShare(decision.reply_draft);
        } else if (typeof global.PulseAppShare === 'function') {
          global.PulseAppShare(decision.reply_draft);
        } else {
          copyText(decision.reply_draft);
        }
      });
      var draftActions = el('div', 'chat-appt-actions');
      draftActions.appendChild(shareBtn);
      draftActions.appendChild(copyBtn);
      draftBox.appendChild(draftActions);
      card.appendChild(draftBox);
    }

    if (decision.requires_approval && decision.approval_status === 'PENDING') {
      var btnRow = el('div', 'dock-btn-pair');
      var rejectBtn = el('button', 'btn-secondary', '기존 유지');
      rejectBtn.type = 'button';
      var approveBtn = el('button', 'btn-primary', '시간표 반영');
      approveBtn.type = 'button';

      var rejectRow = el('div', 'reject-reason-row hidden');
      var reasonInput = el('input', 'composer-input');
      reasonInput.type = 'text';
      reasonInput.placeholder = '유지 사유 입력 (예: 운동 9시 고정)';
      var confirmReject = el('button', 'btn-secondary', '확정');
      confirmReject.type = 'button';
      confirmReject.style.padding = '0 12px';

      rejectBtn.addEventListener('click', function () {
        rejectRow.classList.toggle('hidden');
        if (!rejectRow.classList.contains('hidden')) reasonInput.focus();
      });

      confirmReject.addEventListener('click', function () {
        if (typeof handlers.onReject === 'function') {
          handlers.onReject(decision.id, reasonInput.value.trim() || '사용자 거절');
        }
      });

      approveBtn.addEventListener('click', function () {
        openScheduleDiffModal(decision);
      });

      rejectRow.appendChild(reasonInput);
      rejectRow.appendChild(confirmReject);
      btnRow.appendChild(rejectBtn);
      btnRow.appendChild(approveBtn);
      card.appendChild(btnRow);
      card.appendChild(rejectRow);
    } else if (decision.approval_status === 'APPROVED') {
      card.appendChild(el('div', 'chat-sys', '시간표 반영 완료'));
      if (typeof handlers.onUndo === 'function') {
        var undoRow = el('div', 'chat-appt-actions');
        var undoBtn = el('button', 'chat-appt-btn', '방금 반영 되돌리기');
        undoBtn.type = 'button';
        undoBtn.addEventListener('click', function () {
          undoBtn.disabled = true;
          undoBtn.textContent = '되돌리는 중...';
          handlers.onUndo(decision.id);
        });
        undoRow.appendChild(undoBtn);
        card.appendChild(undoRow);
      }
    } else if (decision.approval_status === 'UNDONE') {
      card.appendChild(el('div', 'chat-sys', '이전 시간표로 되돌려졌어요'));
    } else if (decision.approval_status === 'REJECTED') {
      card.appendChild(el('div', 'chat-sys', '기존 일정 유지됨' + (decision.reject_reason ? ' (' + decision.reject_reason + ')' : '')));
    }

    if (decision.route_info && decision.route_info.destination && typeof handlers.onViewMap === 'function') {
      var extraRow = el('div', 'chat-appt-actions');
      var mapBtn = el('button', 'chat-appt-btn', '동선 지도 보기');
      mapBtn.type = 'button';
      mapBtn.addEventListener('click', function () {
        handlers.onViewMap(decision.route_info.destination);
      });
      extraRow.appendChild(mapBtn);
      card.appendChild(extraRow);
    }

    return card;
  }

  function buildRouteTaskCard(routeInfo, msgText, appState) {
    var st = appState || latestAppState;
    var r = routeInfo;
    var text = String(msgText || '');
    if (!r) {
      if (/(에타|에브리타임|플러그인|설치|스크린샷|스샷|어느 쪽|골라|추천|후보)/.test(text) && !/(어떻게 가|길찾기|예상 택시비)/.test(text)) return null;
      if (!/(어떻게 가|길찾기|예상 택시비|소요 시간|분\s*걸려|경로|출발\s*:|방면)/.test(text)) return null;
      var decs = (st && st.decisions) || [];
      for (var d = 0; d < decs.length; d++) {
        if (decs[d].route_info && decs[d].route_info.origin && decs[d].route_info.destination) {
          r = decs[d].route_info;
          break;
        }
      }
      if (!r) {
        var guessedDest = '신부동 터미널';
        if (text.indexOf('터미널') !== -1 || text.indexOf('신부동') !== -1) guessedDest = '신부동 터미널';
        else if (text.indexOf('천안역') !== -1) guessedDest = '천안역';
        else if (text.indexOf('캠퍼스') !== -1) guessedDest = '대학 캠퍼스';
        else if (text.indexOf('두정역') !== -1) guessedDest = '두정역';
        var originLbl = (st && st.user_location && st.user_location.label) || '현재 위치';
        if (guessedDest === originLbl || originLbl.indexOf(guessedDest) !== -1) guessedDest = '신부동 터미널';
        r = {
          origin: originLbl,
          destination: guessedDest,
          duration_minutes: 18,
          distance_km: 3.1,
          mode: (st && st.active_profile && st.active_profile.preferred_transport === 'TAXI_ALLOWED') ? 'TAXI' : 'TRANSIT'
        };
      }
    }
    if (!r || !r.origin || !r.destination) return null;

    var card = el('div', 'chat-concept-b-stack');
    var mapWrap = el('div', 'chat-concept-b-map-card');
    var mapHost = el('div', 'chat-concept-b-map');
    var mapId = 'chat-nmap-' + Math.random().toString(36).slice(2, 9);
    mapHost.id = mapId;
    mapWrap.appendChild(mapHost);
    card.appendChild(mapWrap);

    var modeBox = el('div', 'chat-concept-b-mode-card');

    var segRow = el('div', 'naver-mode-seg');
    var modeDefs = [
      { key: 'transit', label: '대중교통' },
      { key: 'taxi', label: '택시' },
      { key: 'walk', label: '도보' }
    ];
    var activeMode = (r.mode === 'TAXI') ? 'taxi' : (r.mode === 'WALK') ? 'walk' : 'transit';
    var activeRoute = r;
    var compareCache = { transit: r, taxi: r, walk: r };

    var modeBtns = {};

    function drawInlineMap(routeObj) {
      if (!routeObj) return;
      activeRoute = routeObj;

      if (typeof global.renderNaverMapInto === 'function') {
        global.renderNaverMapInto(mapHost, routeObj, activeMode);
      }
    }

    var baseMins = Number(r.duration_minutes) || 20;
    var baseDist = Number(r.distance_km || 3.0);
    var initMins = {
      transit: r.mode === 'TRANSIT' ? baseMins : Math.max(5, Math.round(baseMins * 1.8 + 8)),
      taxi: r.mode === 'TAXI' ? baseMins : Math.max(3, Math.round((baseMins - 8) / 1.8)),
      walk: Math.max(1, Math.round(baseDist / 4.2 * 60))
    };

    modeDefs.forEach(function (md) {
      var b = el('button', 'naver-mode-btn' + (md.key === activeMode ? ' is-active' : ''));
      b.type = 'button';
      b.appendChild(el('span', 'mode-lbl', md.label));
      var sp = el('span', 'mode-min', initMins[md.key] + '분');
      b.appendChild(sp);
      b.addEventListener('click', function () {
        activeMode = md.key;
        modeDefs.forEach(function (x) {
          modeBtns[x.key].classList.toggle('is-active', x.key === activeMode);
        });
        drawInlineMap(compareCache[activeMode] || activeRoute);
      });
      modeBtns[md.key] = b;
      segRow.appendChild(b);
    });
    modeBox.appendChild(segRow);

    var ctaBar = el('div', 'appt-float-actions');
    var scheduleBtn = el('button', 'appt-float-btn is-schedule is-full', '이 경로로 일정 잡기');
    scheduleBtn.type = 'button';
    scheduleBtn.addEventListener('click', function () {
      var targetDest = (activeRoute && activeRoute.destination) || r.destination || '목적지';
      var modeLabel = activeMode === 'taxi' ? '택시' : (activeMode === 'walk' ? '도보' : '대중교통');
      var mins = Number((activeRoute && activeRoute.duration_minutes) || r.duration_minutes) || 0;
      var prompt = targetDest + ' 가는 일정 지금 바로 1시간 일정으로 버스 시간 맞춰서 일정표에 추가해줘 (' + modeLabel + (mins > 0 ? ' ' + mins + '분' : '') + ')';
      sendQuickReplyText(prompt);
    });
    ctaBar.appendChild(scheduleBtn);
    modeBox.appendChild(ctaBar);
    card.appendChild(modeBox);

    requestAnimationFrame(function () {
      var hasRealPath = Array.isArray(r.path) && r.path.length >= 3;
      if (hasRealPath) {
        drawInlineMap(r);
      }
      var cacheKey = String(r.origin || '') + '::' + String(r.destination || '');
      function applyCompare(cmp) {
        if (cmp && cmp.transit) {
          compareCache = cmp;
          modeDefs.forEach(function (x) {
            var sp = modeBtns[x.key] && modeBtns[x.key].querySelector('.mode-min');
            if (sp && cmp[x.key]) sp.textContent = cmp[x.key].duration_minutes + '분';
          });
          drawInlineMap(cmp[activeMode] || r);
        } else if (!hasRealPath) {
          drawInlineMap(r);
        }
      }
      if (routeCompareCache[cacheKey]) {
        applyCompare(routeCompareCache[cacheKey]);
        return;
      }
      if (!routeCompareInflight[cacheKey]) {
        var cmpUrl = '/api/route/compare?destination=' + encodeURIComponent(r.destination) + '&origin=' + encodeURIComponent(r.origin);
        routeCompareInflight[cacheKey] = fetch(cmpUrl)
          .then(function (resp) { return resp.json(); })
          .then(function (cmp) {
            if (cmp && cmp.transit) routeCompareCache[cacheKey] = cmp;
            delete routeCompareInflight[cacheKey];
            return cmp;
          })
          .catch(function (err) {
            delete routeCompareInflight[cacheKey];
            throw err;
          });
      }
      routeCompareInflight[cacheKey]
        .then(applyCompare)
        .catch(function () {
          if (!hasRealPath) drawInlineMap(r);
        });
    });

    return card;
  }

  function buildAppointmentQuickCard() {
    return null;
  }

  var CHAT_PLUGIN_META = {
    'campus-timetable': {
      icon: '🎓',
      name: '캠퍼스',
      desc: '에타 시간표 스크린샷을 올리면 수업·강의실·종료 시각을 자동 등록해요.'
    },
    'bus-eta': {
      icon: '🚌',
      name: '시내버스 실시간 배차',
      desc: '노선 번호와 정류장별 다음 버스 도착 시각을 동선에 반영해요.'
    },
    'toss-notif': {
      icon: '💸',
      name: '토스 알림 분석',
      desc: '토스 결제·송금 알림을 분석해 방문 장소와 지출을 정리해요.'
    },
    'google-calendar': {
      icon: '📅',
      name: 'Google 캘린더',
      desc: '구글 캘린더(.ics) 주소를 입력하면 채팅창에서 바로 연결·동기화해요.'
    },
    'notion-sync': {
      icon: '📝',
      name: 'Notion 데이터베이스',
      desc: '노션 Integration Token과 Database ID를 입력해 바로 연결해요.'
    },
    'call-recorder': {
      icon: '🎙️',
      name: '통화 녹음 · 필사',
      desc: '통화가 끝나면 자동 녹음·전사해 약속 변경을 일정에 반영해요.'
    }
  };

  function detectPluginIdFromMsg(msg) {
    var evs = Array.isArray(msg && msg.tool_events) ? msg.tool_events : [];
    for (var i = 0; i < evs.length; i++) {
      var ev = evs[i] || {};
      var nm = ev.tool || ev.name || ev.tool_name || '';
      if (nm === 'suggest_plugin_install') {
        var args = ev.args || ev.input || ev.output || {};
        if (typeof args === 'string') {
          try { args = JSON.parse(args); } catch (_) {}
        }
        if (args && args.plugin_id && CHAT_PLUGIN_META[args.plugin_id]) return args.plugin_id;
      }
    }
    var txt = String((msg && msg.content) || '');
    if (/(구글\s*캘린더|Google\s*캘린더|gcal)/i.test(txt) && /(설치|연동|연결|세팅|동기화|카드)/.test(txt)) {
      return 'google-calendar';
    }
    if (/(노션|Notion)/i.test(txt) && /(설치|연동|연결|세팅|토큰|불러|카드)/.test(txt)) {
      return 'notion-sync';
    }
    if (/(통화\s*녹음|자동\s*전사|필사)/.test(txt) && /(설치|연동|연결|세팅|권한|카드)/.test(txt)) {
      return 'call-recorder';
    }
    if (/(에타|에브리타임|캠퍼스|학사\s*시간표)/.test(txt) && /(설치|연동|연결|세팅|스크린샷|스샷|올려|카드)/.test(txt)) {
      return 'campus-timetable';
    }
    if (/(시내버스|실시간\s*배차)/.test(txt) && /(설치|연동|연결|세팅|카드)/.test(txt)) {
      return 'bus-eta';
    }
    if (/(토스\s*알림)/.test(txt) && /(설치|연동|연결|세팅|분석|카드)/.test(txt)) {
      return 'toss-notif';
    }
    return null;
  }

  function buildPluginInstallCard(msg) {
    var pid = detectPluginIdFromMsg(msg);
    if (!pid || !CHAT_PLUGIN_META[pid]) return null;
    var meta = CHAT_PLUGIN_META[pid];
    var installedList = (latestAppState && Array.isArray(latestAppState.installed_plugins)) ? latestAppState.installed_plugins : [];
    var isInstalled = installedList.indexOf(pid) !== -1;

    var card = el('div', 'chat-plugin-install-card');
    var head = el('div', 'chat-plugin-head');
    head.appendChild(el('div', 'chat-plugin-icon', meta.icon));
    var info = el('div', 'chat-plugin-info');
    info.appendChild(el('div', 'chat-plugin-title', meta.name + ' 플러그인'));
    info.appendChild(el('div', 'chat-plugin-desc', meta.desc));
    head.appendChild(info);
    var statusBadge = el('span', 'chat-plugin-badge' + (isInstalled ? ' is-on' : ''), isInstalled ? '설치됨' : '미설치');
    head.appendChild(statusBadge);
    card.appendChild(head);

    var stepBox = el('div', 'chat-plugin-steps');

    function renderStepControls(installedNow) {
      stepBox.innerHTML = '';
      if (!installedNow) {
        var installBtn = el('button', 'appt-float-btn is-schedule is-full', '설치하고 세팅 시작');
        installBtn.type = 'button';
        installBtn.addEventListener('click', function () {
          installBtn.disabled = true;
          installBtn.textContent = '설치 중...';
          fetch('/api/plugins/toggle', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ plugin_id: pid, enabled: true })
          })
            .then(function (r) { return r.json(); })
            .then(function (res) {
              if (res && res.state) latestAppState = res.state;
              statusBadge.textContent = '설치됨';
              statusBadge.classList.add('is-on');
              renderStepControls(true);
            })
            .catch(function () {
              installBtn.disabled = false;
              installBtn.textContent = '설치하고 세팅 시작';
            });
        });
        stepBox.appendChild(installBtn);
        return;
      }

      if (pid === 'campus-timetable') {
        var guide = el('div', 'chat-plugin-guide', '1단계 완료! 이제 에브리타임(에타) 시간표 스크린샷을 올려주시면 수업을 바로 등록할게요.');
        stepBox.appendChild(guide);

        var uploadLabel = el('label', 'appt-float-btn is-schedule is-full chat-upload-label photo-tap-wrap', '에타 시간표 스샷 올리기');
        var fileInput = document.createElement('input');
        fileInput.type = 'file';
        fileInput.accept = 'image/*';
        fileInput.className = 'native-file-overlay';
        fileInput.addEventListener('change', function () {
          var f = fileInput.files && fileInput.files[0];
          if (!f) return;
          uploadLabel.firstChild.textContent = '시간표 분석 중...';
          var fd = new FormData();
          fd.append('file', f);
          fetch('/api/plugins/campus/screenshot', { method: 'POST', body: fd })
            .then(function (r) { return r.json(); })
            .then(function (res) {
              if (res && res.state) {
                latestAppState = res.state;
                if (typeof handlers.onStateSync === 'function') handlers.onStateSync(res.state);
              }
              uploadLabel.firstChild.textContent = '에타 시간표 등록 완료!';
            })
            .catch(function () {
              uploadLabel.firstChild.textContent = '에타 시간표 스샷 올리기';
            });
        });
        uploadLabel.appendChild(fileInput);
        stepBox.appendChild(uploadLabel);
      } else if (pid === 'bus-eta') {
        stepBox.appendChild(el('div', 'chat-plugin-guide', '설치가 끝났어요! 자주 타시는 정류장을 알려주시거나 경로 탭에서 바로 배차를 확인하세요.'));
      } else if (pid === 'toss-notif') {
        stepBox.appendChild(el('div', 'chat-plugin-guide', '설치 완료! 토스 결제·송금 알림 문구를 채팅창에 붙여넣어 주시면 바로 분석해 기록할게요.'));
      }
    }

    renderStepControls(isInstalled);
    card.appendChild(stepBox);

    if (pid === 'google-calendar') {
      var gForm = el('div', 'chat-inline-connect');
      var gInput = el('input', 'plugin-toss-input');
      gInput.type = 'url';
      gInput.placeholder = '구글 캘린더 비공개 .ics 주소';
      var gBtn = el('button', 'chat-action-btn', '연결 · 동기화');
      gBtn.type = 'button';
      gBtn.addEventListener('click', async function () {
        gBtn.disabled = true;
        gBtn.textContent = '동기화 중...';
        try {
          var gr = await fetch('/api/plugins/gcal/sync', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ics_url: gInput.value.trim() }),
          }).then(function (r) { return r.json(); });
          gBtn.textContent = '연결 완료 (' + (gr.synced_count || 0) + '건)';
          if (gr && gr.state && typeof handlers.onStateSync === 'function') handlers.onStateSync(gr.state);
        } catch (_e) {
          gBtn.disabled = false;
          gBtn.textContent = '다시 시도';
        }
      });
      gForm.appendChild(gInput);
      gForm.appendChild(gBtn);
      card.appendChild(gForm);
    } else if (pid === 'notion-sync') {
      var nForm = el('div', 'chat-inline-connect');
      var nTok = el('input', 'plugin-toss-input');
      nTok.type = 'password';
      nTok.placeholder = 'Notion Token (ntn_...)';
      var nDb = el('input', 'plugin-toss-input');
      nDb.type = 'text';
      nDb.placeholder = 'Database ID';
      var nBtn = el('button', 'chat-action-btn', 'Notion 연결하기');
      nBtn.type = 'button';
      nBtn.addEventListener('click', async function () {
        nBtn.disabled = true;
        nBtn.textContent = '연결 중...';
        try {
          var nr = await fetch('/api/plugins/notion/sync', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token: nTok.value.trim(), database_id: nDb.value.trim() }),
          }).then(function (r) { return r.json(); });
          if (nr && nr.ok) {
            nBtn.textContent = '연결 완료 (' + (nr.count || 0) + '건)';
          } else {
            throw new Error('fail');
          }
        } catch (_e) {
          nBtn.disabled = false;
          nBtn.textContent = '토큰 확인 후 다시 시도';
        }
      });
      nForm.appendChild(nTok);
      nForm.appendChild(nDb);
      nForm.appendChild(nBtn);
      card.appendChild(nForm);
    }

    return card;
  }

  function humanizeAssistantText(text) {
    var out = String(text || '');
    if (!out) return '';
    return out
      .replace(/\(blk_[a-zA-Z0-9_]+\s*,\s*/gi, '(')
      .replace(/,\s*blk_[a-zA-Z0-9_]+\)/gi, ')')
      .replace(/\(\s*blk_[a-zA-Z0-9_]+\s*\)/gi, '')
      .replace(/\bblk_[a-zA-Z0-9_]+\b/gi, '')
      .replace(/\(\s*(\d+)\s*분\s*지연\s*(?:,\s*[^)]*)?\)/gi, ' — $1분 지연될 것 같아요~')
      .replace(/\(\s*(대중교통|택시|도보)\s*(\d+)\s*분\s*(?:,\s*(?:TENTATIVE|CONFIRMED|임시\s*배치|확정))?\s*\)/gi, ' · $1 $2분 정도 걸려요')
      .replace(/\(\s*(?:SOFT|HARD|유연(?:\s*일정)?|고정(?:\s*약속)?)\s*(?:순연|유지|조정|변경)?(?:\s*,\s*[^)]*)?\)/gi, '')
      .replace(/\bprotect_workout_same_day(?:에 따라)?\b/gi, '당일 운동 일정을 지키기 위해')
      .replace(/\bHARD\s*유지\b/gi, '')
      .replace(/\bSOFT\s*순연\b/gi, '')
      .replace(/\bSOFT\s*유연\b/gi, '')
      .replace(/\bTENTATIVE\b/gi, '')
      .replace(/\bCONFIRMED\b/gi, '')
      .replace(/\bHARD\b/gi, '꼭 지켜야 하는 약속')
      .replace(/\bSOFT\b/gi, '시간 조정 가능한 일정')
      .replace(/이동\s*블록\s*신규\s*배치/g, '이동 시간')
      .replace(/이동\s*블록/g, '이동 시간')
      .replace(/\(\s*,\s*|\s*,\s*\)/g, '')
      .replace(/\(\s*\)/g, '')
      .replace(/[ \t]{2,}/g, ' ')
      .replace(/\s+\./g, '.')
      .trim();
  }

  function parseInlineScheduleItems(rawText) {
    var txt = humanizeAssistantText(rawText);
    if (!txt) return null;
    // Match patterns like "제목: 19:00~20:30 ... → 19:20~20:50 ..." or "제목: 18:20~18:55 ..."
    var itemRe = /([^.。\n:]{2,24}):\s*(\d{1,2}:\d{2})\s*[~–-]\s*(\d{1,2}:\d{2})([^.\n]*)/g;
    var items = [];
    var matchedSpans = [];
    var m;
    while ((m = itemRe.exec(txt)) !== null) {
      var title = m[1].trim();
      var s1 = m[2];
      var e1 = m[3];
      var rest = String(m[4] || '').trim();
      var arrowMatch = /→\s*(\d{1,2}:\d{2})\s*[~–-]\s*(\d{1,2}:\d{2})(.*)$/.exec(rest);
      var isTravel = /이동/.test(title);
      var isChanged = Boolean(arrowMatch);
      var timeMain = isChanged ? (s1 + ' → ' + arrowMatch[1]) : (s1 + '–' + e1);
      var subText = '';
      var badgeText = '';

      if (isChanged) {
        var beforePlace = rest.slice(0, arrowMatch.index).trim();
        var afterPart = String(arrowMatch[3] || '').trim();
        var delayMatch = /(\d+)\s*분\s*지연/.exec(afterPart);
        if (delayMatch) badgeText = delayMatch[1] + '분 지연';
        var cleanAfterPlace = afterPart
          .replace(/[—·]\s*\d+\s*분\s*지연될\s*것\s*같아요~?/g, '')
          .replace(/\(.*?\)/g, '')
          .trim();
        if (beforePlace && cleanAfterPlace && beforePlace !== cleanAfterPlace) {
          subText = beforePlace + ' → ' + cleanAfterPlace;
        } else {
          subText = cleanAfterPlace || beforePlace;
        }
      } else {
        var durMatch = /(대중교통|택시|도보)\s*(\d+)\s*분/.exec(rest);
        if (durMatch) badgeText = durMatch[1] + ' ' + durMatch[2] + '분';
        subText = rest
          .replace(/[—·]\s*(대중교통|택시|도보)\s*\d+\s*분[^.\n]*/g, '')
          .replace(/\(.*?\)/g, '')
          .trim();
      }

      items.push({
        title: title,
        timeMain: timeMain,
        subText: subText,
        badgeText: badgeText,
        isTravel: isTravel,
        isChanged: isChanged
      });
      matchedSpans.push(m[0]);
    }
    if (items.length < 2) return null;

    var stripped = txt;
    for (var i = 0; i < matchedSpans.length; i++) {
      stripped = stripped.replace(matchedSpans[i], '');
    }
    stripped = stripped.replace(/^[.\s]+|[.\s]+$/g, '').replace(/[.\s]{2,}/g, ' ').trim();
    if (!stripped) {
      var firstChanged = null;
      for (var j = 0; j < items.length; j++) {
        if (items[j].badgeText && items[j].badgeText.indexOf('지연') !== -1) {
          firstChanged = items[j];
          break;
        }
      }
      stripped = firstChanged
        ? (firstChanged.title + '이 ' + firstChanged.badgeText.replace('지연', '정도 지연') + '될 것 같아요~ 일정과 이동 시간을 맞춰둘게요.')
        : '변경된 일정과 이동 시간을 이렇게 정리했어요.';
    }
    return { summaryText: stripped, items: items };
  }

  function buildInlineScheduleCard(items) {
    if (!Array.isArray(items) || !items.length) return null;
    var card = el('div', 'chat-inline-sched-card');
    items.forEach(function (it) {
      var row = el('div', 'chat-inline-sched-row' + (it.isTravel ? ' is-travel' : '') + (it.isChanged ? ' is-changed' : ''));
      row.appendChild(el('span', 'chat-inline-time-col', it.timeMain));

      var copy = el('div', 'chat-inline-sched-copy');
      copy.appendChild(el('strong', 'chat-inline-sched-title', it.title));
      var subParts = [];
      if (it.subText) subParts.push(it.subText);
      if (it.isTravel && it.badgeText) subParts.push(it.badgeText);
      if (subParts.length) {
        copy.appendChild(el('div', 'chat-inline-sched-sub', subParts.join(' · ')));
      }
      row.appendChild(copy);
      card.appendChild(row);
    });
    return card;
  }

  function setRichText(node, rawText) {
    var clean = humanizeAssistantText(rawText);
    var escaped = clean
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;');
    node.innerHTML = escaped.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  }

  function splitBubbles(text) {
    return String(text || '')
      .split(/\n\s*---\s*\n/)
      .map(function (s) { return s.trim(); })
      .filter(Boolean);
  }

  var NUMERIC_FIELD_RE = /(몇\s*(?:살|개|번|분|명|잔|원|시간|일|kcal)|나이|연령|금액|예산|월세|용돈|개월|년생|수량|인원|퍼센트)/;
  var NON_NUMERIC_QUESTION_RE = /(몇\s*시|시간대|언제|어디|누구|무엇|뭐|어떻게|왜|이름|학교|직장|장소)/;
  var EXPLICIT_NUMERIC_FIELD_RE = /(몇\s*(?:살|개|번|분|명|잔|원|시간)|나이|연령|금액|예산|월세|용돈|개월|년생|수량|인원|퍼센트)/;

  function inferNumericInput(text) {
    var raw = String(text || '').trim();
    if (!raw) return false;
    var lines = raw.split(/\n+/).map(function (line) { return line.trim(); }).filter(Boolean);
    var lastLine = lines.length ? lines[lines.length - 1] : raw;
    if (lastLine.indexOf('?') === -1 && lastLine.indexOf('？') === -1) return false;
    if (!NUMERIC_FIELD_RE.test(lastLine)) return false;
    if (NON_NUMERIC_QUESTION_RE.test(lastLine) && !EXPLICIT_NUMERIC_FIELD_RE.test(lastLine)) return false;
    return true;
  }

  function messageInputType(msg) {
    if (!msg) return '';
    var raw = String(msg.content || '');
    var direct = raw.match(/^\s*INPUT_TYPE\s*:\s*(number|text)\s*$/im);
    if (direct) return direct[1].toLowerCase();
    var events = Array.isArray(msg.tool_events) ? msg.tool_events : [];
    for (var i = events.length - 1; i >= 0; i--) {
      var ev = events[i] || {};
      if (String(ev.tool || ev.name || '') !== 'onboarding') continue;
      var out = parseMaybeJson(ev.output);
      if (out && out.input_type) {
        return String(out.input_type).toLowerCase() === 'number' ? 'number' : 'text';
      }
    }
    return '';
  }

  function resolveInputType(msg, text) {
    var explicit = messageInputType(msg);
    if (explicit) return explicit;
    var raw = String(text != null ? text : ((msg && msg.content) || ''));
    return inferNumericInput(conversationCleanText(raw)) ? 'number' : 'text';
  }

  function focusNumberInput() {
    var inp = document.getElementById('chat-input');
    if (!inp || inp.getAttribute('data-input-mode') !== 'number') return;
    try {
      inp.focus({ preventScroll: true });
    } catch (_e) {
      inp.focus();
    }
    try {
      if (inp.setSelectionRange) inp.setSelectionRange(inp.value.length, inp.value.length);
    } catch (_e2) {}
    try {
      if (window.PulseNative && typeof window.PulseNative.showKeyboard === 'function') {
        window.PulseNative.showKeyboard();
      }
    } catch (_e3) {}
  }

  function setChatInputMode(mode) {
    var inp = document.getElementById('chat-input');
    if (!inp) return;
    var isNumber = mode === 'number';
    var prevMode = inp.getAttribute('data-input-mode');
    inp.setAttribute('data-input-mode', isNumber ? 'number' : 'text');
    inp.setAttribute('type', isNumber ? 'tel' : 'text');
    inp.setAttribute('inputmode', isNumber ? 'numeric' : 'text');
    if (isNumber) {
      inp.setAttribute('pattern', '[0-9]*');
      inp.setAttribute('enterkeyhint', 'send');
    } else {
      inp.removeAttribute('pattern');
      inp.removeAttribute('enterkeyhint');
    }
    inp.classList.toggle('is-number-input', isNumber);
    inp.placeholder = isNumber ? '입력해 주세요' : '메시지 보내기';
    var bar = inp.closest ? inp.closest('.composer-bar') : null;
    if (bar) bar.classList.toggle('is-number-mode', isNumber);
    var composer = inp.closest ? inp.closest('.chat-composer') : null;
    if (composer) composer.classList.toggle('is-number-mode', isNumber);
    var quickChips = document.getElementById('quick-chips');
    if (quickChips && isNumber) quickChips.classList.add('hidden');
    if (isNumber) {
      var digits = inp.value.replace(/[^0-9]/g, '');
      if (digits !== inp.value) inp.value = digits;
      var sheet = document.getElementById('chat-sheet-backdrop');
      if (sheet && !sheet.classList.contains('hidden') && prevMode !== 'number') {
        setTimeout(focusNumberInput, 60);
        setTimeout(focusNumberInput, 280);
      }
    }
  }

  function sendQuickReplyText(optText) {
    var inp = document.getElementById('chat-input');
    var frm = document.getElementById('chat-form');
    var sendBtn = document.getElementById('btn-send-chat');
    if (inp && frm) {
      setChatInputMode('text');
      inp.value = optText;
      if (sendBtn && typeof sendBtn.click === 'function') {
        sendBtn.click();
      } else if (typeof frm.requestSubmit === 'function') {
        frm.requestSubmit();
      } else {
        frm.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
      }
    }
  }

  function buildOptionsRow(options) {
    if (!Array.isArray(options) || !options.length) return null;
    var card = el('div', 'chat-options-glass-card');
    var track = el('div', 'chat-options-seg');
    var shown = options.slice(0, 4);
    track.style.gridTemplateColumns = 'repeat(' + (shown.length === 4 ? 2 : Math.min(3, shown.length)) + ', minmax(0, 1fr))';
    shown.forEach(function (optText) {
      var btn = el('button', 'chat-option-seg-btn', optText);
      btn.type = 'button';
      btn.addEventListener('click', function () {
        btn.classList.add('is-active');
        card.remove();
        sendQuickReplyText(optText);
      });
      track.appendChild(btn);
    });
    card.appendChild(track);
    return card;
  }

  function buildLambdaInlineUiCard(fullText) {
    var txt = String(fullText || '');
    if (txt.indexOf('여유 시간대') !== -1 || txt.indexOf('비어 있는 시간') !== -1) {
      var matches = txt.match(/\d{2}:\d{2}\s*[~–-]\s*\d{2}:\d{2}/g) || [];
      if (matches.length) {
        var slotCard = el('div', 'lambda-inline-card');
        slotCard.appendChild(el('div', 'lambda-inline-head', '비어 있는 시간 · 탭해서 일정 잡기'));
        matches.slice(0, 3).forEach(function (slot) {
          var sRow = el('button', 'lambda-inline-row');
          sRow.type = 'button';
          var sLeft = el('div', 'lambda-inline-left');
          sLeft.appendChild(el('strong', 'lambda-inline-name', slot));
          sLeft.appendChild(el('span', 'lambda-inline-sub', '새 일정 넣기 가능'));
          sRow.appendChild(sLeft);
          sRow.appendChild(el('span', 'lambda-inline-cta', '선택'));
          sRow.addEventListener('click', function () {
            sendQuickReplyText(slot + ' 시간대에 새 일정 잡고 싶어');
          });
          slotCard.appendChild(sRow);
        });
        return slotCard;
      }
    }
    return null;
  }

  function buildCallDialogueCard(rawContent) {
    var m = String(rawContent || '').match(/\[CALL_DIALOGUE:([^\]]+)\]([\s\S]*?)\[\/CALL_DIALOGUE\]/);
    if (!m) return null;
    var callerName = m[1].trim() || '상대방';
    var lines = m[2].split('\n').map(function (l) { return l.trim(); }).filter(Boolean);
    if (!lines.length) return null;

    var card = el('div', 'call-chat-card');
    var head = el('div', 'call-chat-head');
    head.appendChild(el('span', 'call-chat-title', '🎙️ ' + callerName + ' 통화 내용'));
    head.appendChild(el('span', 'chat-action-badge', '화자 구분'));
    card.appendChild(head);

    var thread = el('div', 'call-chat-thread');
    lines.forEach(function (ln, idx) {
      var isMe = ln.indexOf('나:') === 0;
      var bodyTxt = ln.replace(/^[^:]+:\s*/, '');
      var row = el('div', 'call-bubble-row' + (isMe ? ' is-me' : ''));
      row.appendChild(el('span', 'call-speaker-lbl', isMe ? '나' : callerName));
      row.appendChild(el('div', 'call-bubble' + (isMe ? ' is-me' : ' is-caller'), bodyTxt));
      thread.appendChild(row);
    });
    card.appendChild(thread);
    return card;
  }

  function buildPhoneUseCard(msg) {
    var events = Array.isArray(msg && msg.tool_events) ? msg.tool_events : [];
    var taskId = '';
    var goal = '';
    var queued = false;
    for (var i = 0; i < events.length; i++) {
      var te = events[i] || {};
      var tool = String(te.tool || '');
      if (tool !== 'phone_use' && tool !== 'request_phone_use') continue;
      var out = te.output && typeof te.output === 'object' ? te.output : {};
      var task = out.task && typeof out.task === 'object' ? out.task : {};
      var outStatus = String(out.status || task.status || '').toUpperCase();
      if (tool === 'phone_use' && outStatus === 'COMPLETED') continue;
      taskId = String(out.task_id || task.id || (te.input && te.input.task_id) || '');
      goal = String((te.input && te.input.goal) || out.goal || task.goal || '').trim();
      queued = tool === 'request_phone_use' || outStatus === 'QUEUED' || outStatus === 'PENDING' || !outStatus;
      if (goal || taskId) break;
    }
    if (!goal && !taskId) return null;
    if (!goal) goal = '휴대폰 작업';
    if (!queued && !taskId) return null;

    var liveTask = null;
    var tasks = latestAppState && Array.isArray(latestAppState.phone_use_tasks) ? latestAppState.phone_use_tasks : [];
    for (var t = 0; t < tasks.length; t++) {
      if (taskId && String(tasks[t].id) === taskId) {
        liveTask = tasks[t];
        break;
      }
    }
    var status = String((liveTask && liveTask.status) || 'PENDING').toUpperCase();
    var card = el('div', 'chat-appt-card');
    var head = el('div', 'chat-appt-head');
    head.appendChild(el('span', 'chat-appt-badge', '화면 자동 제어'));
    head.appendChild(el('span', 'chat-appt-status', status === 'COMPLETED' ? '완료' : (status === 'RUNNING' ? '실행 중' : '대기')));
    card.appendChild(head);
    var body = el('div', 'chat-appt-body');
    body.appendChild(el('div', 'chat-appt-title', goal));
    var metaText =
      status === 'COMPLETED'
        ? '휴대폰 작업을 마쳤어요.'
        : status === 'FAILED'
          ? '작업을 끝내지 못했어요.'
          : status === 'RUNNING'
            ? '휴대폰에서 목표를 실행하고 있어요. 끝나면 결과를 이어서 알려줄게요.'
            : '실행을 기다리고 있어요.';
    body.appendChild(el('div', 'chat-appt-meta', metaText));
    card.appendChild(body);
    var actions = el('div', 'chat-appt-actions');
    var hasNative =
      !!(window.PulseNative && (typeof window.PulseNative.startPhoneUse === 'function' || typeof window.PulseNative.startPhoneAgent === 'function'));
    if (status !== 'COMPLETED' && status !== 'FAILED' && hasNative) {
      if (status === 'PENDING') {
        var startBtn = el('button', 'btn-primary', '지금 실행');
        startBtn.type = 'button';
        startBtn.addEventListener('click', function () {
          window.PulsePhoneTaskSeen = window.PulsePhoneTaskSeen || {};
          if (taskId) window.PulsePhoneTaskSeen[taskId] = true;
          var res = typeof window.PulseNative.startPhoneUse === 'function'
            ? window.PulseNative.startPhoneUse(goal, taskId, 'chat')
            : window.PulseNative.startPhoneAgent(goal);
          if (res && res !== 'OK') {
            if (taskId && window.PulsePhoneTaskSeen) delete window.PulsePhoneTaskSeen[taskId];
            metaText = res;
            body.lastChild.textContent = res;
          }
        });
        actions.appendChild(startBtn);
      }
      var stopBtn = el('button', 'btn-secondary', '제어 중지');
      stopBtn.type = 'button';
      stopBtn.addEventListener('click', function () {
        if (window.PulseNative && typeof window.PulseNative.stopPhoneAgent === 'function') {
          window.PulseNative.stopPhoneAgent();
          body.lastChild.textContent = '화면 제어를 중지했어요.';
        }
      });
      actions.appendChild(stopBtn);
    }
    if (actions.children.length) card.appendChild(actions);
    return card;
  }

  function parseMaybeJson(value) {
    if (typeof value !== 'string') return value;
    var trimmed = value.trim();
    if (!trimmed || (trimmed.charAt(0) !== '{' && trimmed.charAt(0) !== '[')) return value;
    try { return JSON.parse(trimmed); } catch (_) { return value; }
  }

  function conversationCleanText(raw) {
    return String(raw || '')
      .replace(/\[CALL_DIALOGUE:[^\]]+\][\s\S]*?\[\/CALL_DIALOGUE\]/g, '')
      .replace(/^OPTIONS:.*$/gim, '')
      .replace(/^PHONE_CONTROL:.*$/gim, '')
      .replace(/^THOUGHT:.*$/gim, '')
      .replace(/^INPUT_TYPE:.*$/gim, '')
      .trim();
  }

  function conversationTruncate(text, max) {
    var s = String(text || '').replace(/[ \t]+/g, ' ').trim();
    if (!s || s.length <= max) return s;
    return s.slice(0, max - 1).trim() + '…';
  }

  function conversationDedupeKey(who, text) {
    return String(who || '').trim() + '|' + String(text || '').replace(/\s+/g, ' ').trim();
  }

  function findDecisionNotification(decision, appState) {
    if (!decision) return null;
    var notifs = (appState && Array.isArray(appState.notifications))
      ? appState.notifications
      : ((latestAppState && Array.isArray(latestAppState.notifications)) ? latestAppState.notifications : []);
    var nid = String(decision.notification_id || '');
    if (nid) {
      for (var i = 0; i < notifs.length; i++) {
        if (notifs[i] && String(notifs[i].id) === nid) return notifs[i];
      }
    }
    var evLines = Array.isArray(decision.evidence) ? decision.evidence : [];
    for (var j = 0; j < evLines.length; j++) {
      var line = String(evLines[j] || '').trim();
      var m = line.match(/^수신\s*(?:원문|알림)\s*[:：]\s*([\s\S]+)$/);
      if (!m) continue;
      var raw = m[1].trim();
      var nameMatch = raw.match(/^([^(\n]{1,30})\([^)]*\)\s*[-–]\s*([\s\S]+)$/);
      if (nameMatch) return { sender: nameMatch[1].trim(), text: nameMatch[2].trim() };
      return { sender: '알림', text: raw };
    }
    return null;
  }

  function parseCallTranscriptTurns(call) {
    var turns = [];
    if (!call || typeof call !== 'object') return turns;
    var caller = String(call.caller || '상대방').replace(/^통화\s+/, '') || '상대방';
    if (Array.isArray(call.turns) && call.turns.length) {
      for (var i = 0; i < call.turns.length && i < 12; i++) {
        var t = call.turns[i] || {};
        var txt = String(t.text || '').trim();
        if (!txt) continue;
        var isMeTurn = String(t.speaker || '').toLowerCase() === 'me';
        turns.push({ who: isMeTurn ? '나' : caller, side: isMeTurn ? 'me' : 'other', text: txt, kind: '통화' });
      }
      return turns;
    }
    var raw = String(call.transcript_text || '').trim();
    if (!raw) return turns;
    var lines = raw.split(/\n+/).map(function (l) { return l.trim(); }).filter(Boolean);
    var matched = false;
    for (var j = 0; j < lines.length && j < 12; j++) {
      var mm = lines[j].match(/^([^:：]{1,16})\s*[:：]\s*(.+)$/);
      if (!mm) continue;
      matched = true;
      var sp = mm[1].trim();
      var isMe = /^(나|me|user|사용자)$/i.test(sp);
      turns.push({
        who: isMe ? '나' : (sp === '상대방' || sp.toLowerCase() === 'caller' ? caller : sp),
        side: isMe ? 'me' : 'other',
        text: mm[2].trim(),
        kind: '통화'
      });
    }
    if (!matched) {
      var chunks = raw.split(/\n+|(?<=[.?!])\s+/).map(function (s) { return s.trim(); }).filter(Boolean);
      if (chunks.length <= 1 && raw.length > 40) chunks = raw.match(/.{1,36}(\s|$)/g) || [raw];
      for (var k = 0; k < chunks.length && k < 8; k++) {
        var meHeuristic = k % 2 === 1;
        turns.push({ who: meHeuristic ? '나' : caller, side: meHeuristic ? 'me' : 'other', text: chunks[k].trim(), kind: '통화' });
      }
    }
    return turns;
  }

  var EVIDENCE_STOPWORDS = {
    오늘: true, 내일: true, 모레: true, 어제: true, 저녁: true, 아침: true, 오전: true, 오후: true,
    새벽: true, 밤: true, 일정: true, 일정표: true, 시간: true, 약속: true, 알려줘: true, 알려주세요: true,
    해줘: true, 해주세요: true, 잡아줘: true, 잡아주세요: true, 보여줘: true, 보여주세요: true,
    있어: true, 있을까: true, 없어: true, 하는: true, 하자: true, 보자: true, 좋아: true,
    응: true, 네: true, 그래: true, 그거: true, 이거: true, 저거: true, 그리고: true,
    근데: true, 할까요: true, 만나기로: true, 내용: true, 확인: true,
    확인해: true, 정리: true, 정리해: true, 등록: true, 변경: true, 추가: true, 삭제: true,
    오늘은: true, 내일은: true, 가능: true, 수정: true, 어때: true, 어때요: true, 보기로: true, 했어: true
  };

  function addEvidenceTokens(text, out) {
    var s = String(text || '').trim();
    if (!s) return;
    var times = s.match(/\d{1,2}\s*(?:시(?:\s*\d{1,2}\s*분|\s*반)?|:\d{2})/g) || [];
    for (var ti = 0; ti < times.length; ti++) {
      var tv = times[ti].replace(/\s+/g, '');
      if (tv) out[tv] = true;
    }
    var parts = s.replace(/[\[\]{}()"'.,!?~…·:;\/]/g, ' ').split(/\s+/);
    for (var i = 0; i < parts.length; i++) {
      var w = String(parts[i] || '').replace(/[()\[\]{}"'.,!?~…·:;\/]/g, '');
      if (!w) continue;
      w = w.replace(/(에서는|에서|으로는|으로|까지|부터|한테|에게|이랑|랑|와|과|은|는|이|가|을|를|의|에|도|만|요)$/, '');
      if (w.length < 2 || EVIDENCE_STOPWORDS[w]) continue;
      out[w] = true;
    }
  }

  function hasEvidenceTokens(text) {
    var out = {};
    addEvidenceTokens(text, out);
    return Object.keys(out).length > 0;
  }

  function collectEvidenceKeywords(decision, events, notif, userText, assistantText) {
    var out = {};
    function add(v) {
      if (v === null || v === undefined) return;
      addEvidenceTokens(String(v), out);
    }
    function addPhrase(v) {
      var s = String(v || '').trim();
      if (s.length < 2 || s.length > 40 || EVIDENCE_STOPWORDS[s]) return;
      out[s] = true;
    }
    if (notif) {
      add(notif.sender); add(notif.room_title); add(notif.text);
      addPhrase(notif.sender); addPhrase(notif.room_title);
    }
    if (userText) add(userText);
    if (assistantText) add(assistantText);
    if (decision) {
      add(decision.diff_summary); add(decision.reply_draft);
      var ev = Array.isArray(decision.evidence) ? decision.evidence : [];
      for (var i = 0; i < ev.length; i++) add(String(ev[i] || '').replace(/^수신\s*(?:원문|알림)\s*[:：]\s*/, ''));
      var before = Array.isArray(decision.before_blocks) ? decision.before_blocks : [];
      var after = Array.isArray(decision.after_blocks) ? decision.after_blocks : [];
      var beforeById = {};
      for (var bi = 0; bi < before.length; bi++) {
        if (before[bi] && before[bi].id) beforeById[before[bi].id] = before[bi];
      }
      var changedBlocks = [];
      for (var ai = 0; ai < after.length; ai++) {
        var ab = after[ai];
        if (!ab) continue;
        var pb = ab.id ? beforeById[ab.id] : null;
        if (!pb || pb.start_time !== ab.start_time || pb.end_time !== ab.end_time || pb.title !== ab.title || pb.location_name !== ab.location_name) {
          changedBlocks.push(ab);
        }
      }
      for (var b = 0; b < changedBlocks.length; b++) {
        add(changedBlocks[b].title); addPhrase(changedBlocks[b].title);
        add(changedBlocks[b].location_name); addPhrase(changedBlocks[b].location_name);
      }
      var ri = decision.route_info;
      if (ri && typeof ri === 'object') {
        add(ri.origin); addPhrase(ri.origin); add(ri.destination); addPhrase(ri.destination);
      }
    }
    for (var ei = 0; ei < events.length; ei++) {
      var evn = events[ei] || {};
      var toolName = String(evn.tool || evn.name || evn.tool_name || '');
      var outv = parseMaybeJson(evn.output != null ? evn.output : (evn.result || ''));
      if (!outv || typeof outv !== 'object') continue;
      if (toolName === 'get_current_schedule') {
        // Schedule titles/locations already flow in through the assistant reply text.
      } else if (toolName === 'calculate_naver_route') {
        add(outv.origin); addPhrase(outv.origin); add(outv.destination); addPhrase(outv.destination); add(outv.summary);
      } else if (toolName === 'simulate_reschedule' || toolName === 'propose_schedule_patch') {
        add(outv.diff_summary); add(outv.reply_draft);
        var bks = Array.isArray(outv.after_blocks) ? outv.after_blocks : [];
        for (var bk = 0; bk < bks.length; bk++) {
          add(bks[bk] && bks[bk].title); addPhrase(bks[bk] && bks[bk].title);
          add(bks[bk] && bks[bk].location_name); addPhrase(bks[bk] && bks[bk].location_name);
        }
      } else if (toolName === 'add_schedule_with_route') {
        var eb = outv.event_block || {};
        add(eb.title); addPhrase(eb.title); add(eb.location_name); addPhrase(eb.location_name);
        var tb = outv.travel_block || {};
        add(tb.title); add(tb.location_name); add(outv.destination); addPhrase(outv.destination);
      } else if (toolName === 'search_saved_files') {
        add(outv.query);
      }
    }
    return out;
  }

  function collectStoredEvidenceTurns(list, limitIdx, keywords, notif, msg, prevUser) {
    var arr = Array.isArray(list) ? list : [];
    var maxIdx = typeof limitIdx === 'number' ? Math.min(limitIdx, arr.length) : arr.length;
    var kwKeys = Object.keys(keywords || {});
    if (!kwKeys.length) return [];
    var picked = {};
    for (var i = 0; i < maxIdx; i++) {
      var m = arr[i];
      if (!m) continue;
      if (msg && m.id && msg.id && m.id === msg.id) continue;
      if (prevUser && prevUser.id && m.id && m.id === prevUser.id) continue;
      var role = String(m.role || '');
      if (role !== 'user') continue;
      var txt = conversationCleanText(m.content || '');
      if (!txt) continue;
      var norm = txt.replace(/\s+/g, '');
      var matched = false;
      for (var k = 0; k < kwKeys.length; k++) {
        var kw = kwKeys[k];
        if (txt.indexOf(kw) !== -1 || norm.indexOf(kw.replace(/\s+/g, '')) !== -1) { matched = true; break; }
      }
      if (!matched) continue;
      picked[i] = true;
      if (i + 1 < maxIdx && arr[i + 1] && arr[i + 1].role === 'assistant') picked[i + 1] = true;
    }
    // Keep neighboring turns so short answers like "2" or bare "응" are
    // not dropped between a question and the matched follow-up.
    var expanded = {};
    for (var pi = 0; pi < maxIdx; pi++) {
      if (!picked[pi]) continue;
      for (var delta = -2; delta <= 2; delta++) {
        var ni = pi + delta;
        if (ni < 0 || ni >= maxIdx) continue;
        var near = arr[ni];
        if (!near) continue;
        var nearRole = String(near.role || '');
        if (nearRole !== 'user' && nearRole !== 'assistant') continue;
        if (msg && near.id && msg.id && near.id === msg.id) continue;
        if (prevUser && prevUser.id && near.id && near.id === prevUser.id) continue;
        expanded[ni] = true;
      }
    }
    var idxs = Object.keys(expanded).map(Number).sort(function (a, b) { return a - b; });
    if (idxs.length > 12) idxs = idxs.slice(-12);
    var turns = [];
    for (var j = 0; j < idxs.length; j++) {
      var row = arr[idxs[j]] || {};
      var r = String(row.role || '');
      var text = conversationCleanText(row.content || '');
      if (!text) continue;
      turns.push({
        who: r === 'user' ? '나' : '하루',
        text: text,
        side: r === 'user' ? 'me' : 'other',
        kind: '',
        sortKey: String(row.created_at || '') + ':' + String(idxs[j] + 10000).slice(1)
      });
    }
    return turns;
  }

  function collectRecentChatContext(list, limitIdx, msg) {
    var arr = Array.isArray(list) ? list : [];
    var maxIdx = typeof limitIdx === 'number' ? Math.min(limitIdx, arr.length) : arr.length;
    var anchor = msg && msg.created_at ? Date.parse(String(msg.created_at)) : NaN;
    var out = [];
    var collected = 0;
    for (var i = maxIdx - 1; i >= 0 && collected < 6; i--) {
      var row = arr[i] || {};
      var role = String(row.role || '');
      if (role !== 'user' && role !== 'assistant') continue;
      if (msg && row.id && msg.id && row.id === msg.id) continue;
      var ts = row.created_at ? Date.parse(String(row.created_at)) : NaN;
      if (!isNaN(anchor) && !isNaN(ts) && Math.abs(anchor - ts) > 30 * 60 * 1000) break;
      var txt = conversationCleanText(row.content || '');
      if (!txt) continue;
      out.push({
        who: role === 'user' ? '나' : '하루',
        text: txt,
        side: role === 'user' ? 'me' : 'other',
        kind: '',
        sortKey: String(row.created_at || '') + ':' + String(i + 10000).slice(1)
      });
      collected++;
    }
    out.reverse();
    return out;
  }

  function collectToolConversationTurns(events, notif) {
    var turns = [];
    var notifRoom = notif ? String(notif.room_title || '').trim() : '';
    var notifSender = notif ? String(notif.sender || '').trim() : '';
    for (var i = 0; i < events.length; i++) {
      var ev = events[i] || {};
      var toolName = String(ev.tool || ev.name || ev.tool_name || '');
      var out = parseMaybeJson(ev.output != null ? ev.output : (ev.result || ''));
      if (!out || typeof out !== 'object') continue;
      if (toolName === 'get_call_transcripts') {
        var calls = Array.isArray(out.calls) ? out.calls : [];
        for (var c = 0; c < calls.length && c < 2; c++) {
          var callTurns = parseCallTranscriptTurns(calls[c]);
          for (var k = 0; k < callTurns.length && turns.length < 12; k++) {
            callTurns[k].sortKey = String(calls[c] && (calls[c].created_at || calls[c].timestamp) || '');
            turns.push(callTurns[k]);
          }
        }
      } else if (toolName === 'get_conversation_history') {
        var notifs = Array.isArray(out.notifications) ? out.notifications.slice() : [];
        notifs.sort(function (a, b) {
          return String((a && a.timestamp) || '').localeCompare(String((b && b.timestamp) || ''));
        });
        var start = Math.max(0, notifs.length - 10);
        for (var ni = start; ni < notifs.length && turns.length < 12; ni++) {
          var nf = notifs[ni] || {};
          var ntext = String(nf.text || '').trim();
          if (!ntext) continue;
          var nroom = String(nf.room_title || '').trim();
          var nsender = String(nf.sender || '').trim();
          if (notifRoom && nroom && nroom !== notifRoom && nroom !== notifSender) continue;
          if (notifSender && nsender && nsender !== notifSender && notifRoom && nroom !== notifRoom) continue;
          turns.push({
            who: nsender || nroom || '대화',
            text: ntext,
            side: 'other',
            kind: '',
            sortKey: String(nf.timestamp || '')
          });
        }
      }
    }
    return turns;
  }

  function collectRelatedRoomNotifications(appState, notif) {
    if (!notif || !appState || !Array.isArray(appState.notifications)) return [];
    var room = String(notif.room_title || notif.sender || '').trim();
    var sender = String(notif.sender || '').trim();
    var list = [];
    for (var i = 0; i < appState.notifications.length; i++) {
      var nf = appState.notifications[i] || {};
      var nroom = String(nf.room_title || '').trim();
      var nsender = String(nf.sender || '').trim();
      if (!((room && (nroom === room || nsender === room)) || (sender && (nsender === sender || nroom === sender)))) continue;
      if (!String(nf.text || '').trim()) continue;
      list.push(nf);
    }
    list.sort(function (a, b) {
      return String(a.timestamp || '').localeCompare(String(b.timestamp || ''));
    });
    var start = Math.max(0, list.length - 8);
    var out = [];
    for (var j = start; j < list.length; j++) {
      out.push({
        who: String(list[j].sender || list[j].room_title || '대화').trim() || '대화',
        text: String(list[j].text || '').trim(),
        side: 'other',
        kind: '',
        sortKey: String(list[j].timestamp || '')
      });
    }
    return out;
  }

  function inferEvidenceThought(events, decision, msg) {
    if (msg && typeof msg.thought === 'string' && msg.thought.trim()) return msg.thought.trim();
    if (decision && typeof decision.reason === 'string' && decision.reason.trim()) return decision.reason.trim();
    if (events.length && events.every(function (ev) {
      return String((ev && (ev.tool || ev.name)) || '') === 'onboarding';
    })) return '';
    var names = {};
    for (var i = 0; i < events.length; i++) {
      var nm = String((events[i] && (events[i].tool || events[i].name)) || '');
      if (nm) names[nm] = true;
    }
    if (names.calculate_naver_route && names.simulate_reschedule) {
      return '이동 시간과 일정 충돌을 먼저 계산해 보고, 무리 없이 지킬 수 있는 방법을 골랐어요.';
    }
    if (names.calculate_naver_route) return '현재 위치와 일정을 기준으로 이동 시간을 비교해서 가장 현실적인 경로를 골랐어요.';
    if (names.get_current_schedule || names.get_user_profile) return '지금 일정과 평소 이동 습관을 함께 확인해서 답을 맞췄어요.';
    if (names.request_phone_use || names.phone_use) return '휴대폰에서 직접 확인하는 게 가장 빠르고 정확해 보여서 화면 제어로 넘겼어요.';
    if (events.length) return '필요한 내용을 직접 확인한 뒤 지금 상황에 맞게 정리해봤어요.';
    return '';
  }

  function buildEvidenceChatCard(msg, decision, opts) {
    opts = opts || {};
    var events = [];
    var rawEvents = Array.isArray(msg && msg.tool_events) ? msg.tool_events : [];
    for (var ei = 0; ei < rawEvents.length; ei++) {
      if (rawEvents[ei] && typeof rawEvents[ei] === 'object') events.push(rawEvents[ei]);
    }
    if (events.length && events.every(function (ev) {
      return String((ev && (ev.tool || ev.name)) || '') === 'onboarding';
    })) return null;
    var appState = opts.appState || latestAppState || null;
    var notif = findDecisionNotification(decision, appState);
    var prevUser = opts.prevUser || null;
    var userText = conversationCleanText(opts.userMessage || (prevUser && prevUser.content) || '');
    var assistantRaw = opts.assistantText != null ? opts.assistantText : conversationCleanText(msg && msg.content);
    var keywords = collectEvidenceKeywords(decision, events, notif, userText, assistantRaw);
    var storedList = (Array.isArray(opts.messages) && opts.messages.length)
      ? opts.messages
      : ((appState && Array.isArray(appState.chat_messages)) ? appState.chat_messages : []);
    var limitIdx = typeof opts.msgIndex === 'number' ? opts.msgIndex : storedList.length;

    var turns = [];
    var seen = {};
    var seenText = {};
    function addTurn(who, text, side, kind, sortKey) {
      var clean = String(text == null ? '' : text).trim();
      if (!clean) return;
      var labelWho = String(who || '').trim() || '대화';
      var key = conversationDedupeKey(labelWho, clean);
      if (seen[key]) return;
      var textKey = clean.replace(/\s+/g, ' ').trim();
      if (seenText[textKey]) return;
      seen[key] = true;
      seenText[textKey] = true;
      turns.push({
        who: labelWho,
        text: clean,
        side: side === 'me' ? 'me' : 'other',
        kind: kind || '',
        sortKey: String(sortKey || '')
      });
    }

    var toolTurns = collectToolConversationTurns(events, notif);
    for (var tt = 0; tt < toolTurns.length; tt++) {
      addTurn(toolTurns[tt].who, toolTurns[tt].text, toolTurns[tt].side, toolTurns[tt].kind, toolTurns[tt].sortKey);
    }
    var roomTurns = [];
    if (notif && !toolTurns.length) {
      roomTurns = collectRelatedRoomNotifications(appState, notif);
      for (var rt = 0; rt < roomTurns.length; rt++) {
        addTurn(roomTurns[rt].who, roomTurns[rt].text, roomTurns[rt].side, roomTurns[rt].kind, roomTurns[rt].sortKey);
      }
    }
    if (notif) {
      addTurn(notif.sender || notif.room_title || '상대방', notif.text || '', 'other', '', notif.timestamp || '');
    }

    var withKey = 0;
    for (var sk = 0; sk < turns.length; sk++) if (turns[sk].sortKey) withKey++;
    if (withKey >= 2) {
      turns = turns.map(function (t, idx) { return { turn: t, idx: idx }; })
        .sort(function (a, b) {
          var ak = a.turn.sortKey || '';
          var bk = b.turn.sortKey || '';
          if (ak && bk && ak !== bk) return ak < bk ? -1 : 1;
          if (ak && !bk) return -1;
          if (!ak && bk) return 1;
          return a.idx - b.idx;
        })
        .map(function (x) { return x.turn; });
    }

    var hasRealConversation = Boolean(notif || toolTurns.length || roomTurns.length);
    if (!hasRealConversation || !turns.length) {
      return null;
    }
    var card = el('div', 'call-chat-card evidence-chat-card');
    var head = el('div', 'call-chat-head');
    var titleEl = el('span', 'call-chat-title');
    titleEl.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg><span>근거 대화</span>';
    head.appendChild(titleEl);
    card.appendChild(head);
    var thread = el('div', 'call-chat-thread');
    for (var ti = 0; ti < turns.length; ti++) {
      var turn = turns[ti];
      var row = el('div', 'call-bubble-row' + (turn.side === 'me' ? ' is-me' : ''));
      var label = turn.who + (turn.kind ? ' · ' + turn.kind : '');
      row.appendChild(el('span', 'call-speaker-lbl', label));
      var bubble = el('div', 'call-bubble ' + (turn.side === 'me' ? 'is-me' : 'is-caller'));
      setRichText(bubble, conversationTruncate(turn.text, 1400));
      row.appendChild(bubble);
      thread.appendChild(row);
    }
    card.appendChild(thread);
    return card;
  }

  function buildThoughtBubble(msg, decision, bodyText) {
    var rawEvents = Array.isArray(msg && msg.tool_events) ? msg.tool_events : [];
    var events = rawEvents.filter(function (ev) { return ev && typeof ev === 'object'; });
    var thought = inferEvidenceThought(events, decision, msg);
    if (!thought) return null;
    var cleanThought = conversationTruncate(thought, 320).trim();
    var cleanBody = String(bodyText || '').replace(/\s+/g, ' ').trim();
    if (!cleanThought || (cleanBody && cleanBody.indexOf(cleanThought) !== -1)) {
      return null;
    }
    var bubble = el('div', 'chat-assistant');
    var txtNode = el('div', 'chat-assistant-text');
    setRichText(txtNode, cleanThought);
    bubble.appendChild(txtNode);
    return bubble;
  }

  function buildAssistantMessage(msg, decision, isLastAssistant, opts) {
    var stack = el('div', 'chat-assistant-stack');
    var parts = splitBubbles(msg.content || '');
    if (!parts.length) parts = [''];

    for (var i = 0; i < parts.length; i++) {
      var wrap = el('div', 'chat-assistant');
      var textNode = el('div', 'chat-assistant-text');
      var cleanPart = String(parts[i] || '')
        .replace(/\[CALL_DIALOGUE:[^\]]+\][\s\S]*?\[\/CALL_DIALOGUE\]/g, '')
        .replace(/^OPTIONS:.*$/gim, '')
        .replace(/^PHONE_CONTROL:.*$/gim, '')
        .replace(/^THOUGHT:.*$/gim, '')
        .replace(/^INPUT_TYPE:.*$/gim, '')
        .trim();
      var parsedSched = parseInlineScheduleItems(cleanPart);
      if (parsedSched) {
        setRichText(textNode, parsedSched.summaryText);
        wrap.appendChild(textNode);
        var inlineSchedCard = buildInlineScheduleCard(parsedSched.items);
        if (inlineSchedCard) wrap.appendChild(inlineSchedCard);
      } else {
        setRichText(textNode, cleanPart);
        if (cleanPart) wrap.appendChild(textNode);
      }

      if (i === parts.length - 1) {
        var evidenceCard = buildEvidenceChatCard(msg, decision, opts);
        if (evidenceCard) wrap.appendChild(evidenceCard);
        var callCard = buildCallDialogueCard(msg.content || '');
        if (callCard) wrap.appendChild(callCard);
        var decCard = buildDecisionCard(decision);
        if (decCard) {
          wrap.appendChild(decCard);
        } else {
          var quickCard = buildAppointmentQuickCard(msg.content || '', latestAppState);
          if (quickCard) wrap.appendChild(quickCard);
        }
        var routeCard = (isLastAssistant || (decision && decision.route_info))
          ? buildRouteTaskCard(decision && decision.route_info, msg.content || '', latestAppState)
          : null;
        if (routeCard) wrap.appendChild(routeCard);
        var phoneCard = buildPhoneUseCard(msg);
        if (phoneCard) wrap.appendChild(phoneCard);
        var pluginCard = buildPluginInstallCard(msg, isLastAssistant);
        if (pluginCard) wrap.appendChild(pluginCard);
        var actionCard = buildInlineActionCard(msg);
        if (actionCard) wrap.appendChild(actionCard);
        var lambdaCard = buildLambdaInlineUiCard(msg.content || '');
        if (lambdaCard) wrap.appendChild(lambdaCard);
      }
      stack.appendChild(wrap);
      if (i === parts.length - 1) {
        var thoughtBubble = buildThoughtBubble(msg, decision, msg.content || '');
        if (thoughtBubble) stack.appendChild(thoughtBubble);
      }
      if (i === parts.length - 1 && isLastAssistant) {
        var inlineOpts = [];
        var rawLines = String(msg.content || '').split('\n');
        for (var oi = 0; oi < rawLines.length; oi++) {
          var ot = rawLines[oi].trim();
          if (ot.toUpperCase().indexOf('OPTIONS:') === 0) {
            ot.slice(8).split('|').forEach(function (p) {
              var cp = p.trim();
              if (cp && inlineOpts.length < 4) inlineOpts.push(cp);
            });
          }
        }
        var opts = (lastStreamedOptions && lastStreamedOptions.msgId === msg.id)
          ? lastStreamedOptions.options
          : (inlineOpts.length ? inlineOpts : inferOptionsFromContent(msg.content || ''));
        var optCard = buildOptionsRow(opts);
        if (optCard) stack.appendChild(optCard);
      }
    }

    return stack;
  }

  function buildInlineActionCard(msg) {
    var txt = String((msg && msg.content) || '');
    var cardData = (msg && msg.action_card && typeof msg.action_card === 'object') ? msg.action_card : null;
    if (!cardData && /(권한이 필요|권한을 허용|권한 확인)/.test(txt)) {
      if (/(통화|녹음|마이크)/.test(txt)) {
        cardData = {
          kind: 'enable-feature',
          badge: '권한 요청',
          title: '통화 녹음 · 마이크 권한 켜기',
          desc: '설정으로 이동하지 않고 여기서 바로 권한을 허용할 수 있어요.',
          action: 'grant-call-perms',
          btnLabel: '권한 허용하기',
        };
      } else if (/(위치|GPS)/.test(txt)) {
        cardData = {
          kind: 'enable-feature',
          badge: '권한 요청',
          title: '위치 권한 허용하기',
          desc: '실시간 길찾기와 이동 시간 계산을 위해 위치 권한을 켜요.',
          action: 'grant-location',
          btnLabel: '위치 권한 켜기',
        };
      }
    }
    if (!cardData && txt.indexOf('통화 전사에서 일정 후보를 찾았어요') !== -1) {
      cardData = {
        kind: 'enable-feature',
        badge: '통화 일정 후보',
        title: '통화 내용으로 일정 잡기',
        desc: '방금 전사된 통화 약속을 시간표에 추가할 수 있어요.',
        action: 'schedule-from-call',
        promptText: txt,
        btnLabel: '이 내용으로 일정 잡기',
      };
    }
    if (!cardData && txt.indexOf('버스가') !== -1 && txt.indexOf('택시 타면') !== -1) {
      cardData = {
        kind: 'enable-feature',
        badge: '출발 알림',
        title: '지금 출발 교통수단 선택',
        desc: '바로 버스를 확인하거나 카카오T 택시를 부를 수 있어요.',
        action: 'call-taxi',
        btnLabel: '🚕 지금 택시 부르기',
      };
    }
    if (!cardData && txt.indexOf('지각 양해 톡 초안') !== -1) {
      cardData = {
        kind: 'enable-feature',
        badge: '지각 대처',
        title: '택시 호출 · 지각 톡 보내기',
        desc: '지금 바로 택시를 부르고 도착 예정 시간 톡을 보낼 수 있어요.',
        action: 'call-taxi',
        btnLabel: '🚕 지금 택시 부르기',
      };
    }
    if (!cardData && /(로그인|계정\s*연결|구글\s*계정)/.test(txt) && /(해|눌러|입력|진행|할까요|필요)/.test(txt)) {
      cardData = {
        kind: 'auth-login',
        badge: '계정 로그인',
        title: '채팅에서 바로 로그인',
        desc: '설정창으로 나가지 않고 여기서 바로 로그인할 수 있어요.'
      };
    }
    if (!cardData) return null;

    var card = el('div', 'chat-action-card');
    var head = el('div', 'chat-action-head');
    head.appendChild(el('div', 'chat-action-title', cardData.title || '빠른 실행'));
    head.appendChild(el('span', 'chat-action-badge', cardData.badge || '액션'));
    card.appendChild(head);
    if (cardData.desc) {
      card.appendChild(el('div', 'chat-action-desc', cardData.desc));
    }

    if (cardData.kind === 'file-hits' && Array.isArray(cardData.hits)) {
      var list = el('div', 'chat-file-hit-list');
      cardData.hits.slice(0, 5).forEach(function (hit) {
        var row = el('div', 'chat-file-hit-item');
        var top = el('div', 'chat-file-hit-top');
        top.appendChild(el('span', '', hit.name || '파일'));
        top.appendChild(el('span', 'chat-action-badge', hit.kind || '문서'));
        row.appendChild(top);
        if (hit.preview) {
          row.appendChild(el('div', 'chat-file-hit-preview', hit.preview));
        }
        list.appendChild(row);
      });
      card.appendChild(list);
      return card;
    }

    if (cardData.kind === 'auth-login') {
      var authWrap = el('div', 'chat-inline-connect');
      var emailInp = el('input', 'plugin-toss-input');
      emailInp.type = 'email';
      emailInp.placeholder = '이메일 (예: user@example.com)';
      var pwInp = el('input', 'plugin-toss-input');
      pwInp.type = 'password';
      pwInp.placeholder = '비밀번호';
      var loginBtn = el('button', 'chat-action-btn', '이메일로 로그인');
      loginBtn.type = 'button';
      loginBtn.addEventListener('click', async function () {
        var em = emailInp.value.trim();
        var pw = pwInp.value;
        if (!em || !pw) return;
        loginBtn.disabled = true;
        loginBtn.textContent = '로그인 중...';
        try {
          var r = await fetch('/api/auth/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email: em, password: pw }),
          });
          var d = await r.json();
          if (r.ok && d && d.token) {
            try { localStorage.setItem('pulseroute_auth_token', d.token); } catch (_e) {}
            loginBtn.textContent = '로그인 완료!';
            if (typeof handlers.onToast === 'function') handlers.onToast('로그인되었어요!');
            if (window.PulseAppRefresh) window.PulseAppRefresh();
          } else {
            loginBtn.disabled = false;
            loginBtn.textContent = (d && d.detail) ? d.detail : '다시 시도';
          }
        } catch (_e) {
          loginBtn.disabled = false;
          loginBtn.textContent = '연결 실패';
        }
      });
      var gLoginBtn = el('button', 'chat-appt-btn', 'Google로 로그인');
      gLoginBtn.type = 'button';
      gLoginBtn.addEventListener('click', function () {
        var realG = document.getElementById('google-signin-btn');
        var innerBtn = realG ? realG.querySelector('[role="button"], button, iframe') : null;
        if (innerBtn && innerBtn.click) innerBtn.click();
        else if (typeof handlers.onToast === 'function') handlers.onToast('사용자 탭의 Google 로그인 버튼을 연결했어요.');
      });
      authWrap.appendChild(emailInp);
      authWrap.appendChild(pwInp);
      authWrap.appendChild(loginBtn);
      authWrap.appendChild(gLoginBtn);
      card.appendChild(authWrap);
      return card;
    }

    if (cardData.kind === 'enable-feature') {
      var btn = el('button', 'chat-action-btn', cardData.btnLabel || '바로 켜기');
      btn.type = 'button';
      btn.addEventListener('click', async function () {
        btn.disabled = true;
        try {
          if (cardData.action === 'grant-call-perms') {
            if (window.PulseNative && typeof window.PulseNative.requestCallPermissions === 'function') {
              window.PulseNative.requestCallPermissions();
              btn.textContent = '권한 요청 완료';
            } else {
              btn.textContent = '안드로이드 앱에서 지원돼요';
            }
          } else if (cardData.action === 'grant-location') {
            if (window.PulseNative && typeof window.PulseNative.requestLocation === 'function') {
              window.PulseNative.requestLocation();
              btn.textContent = '위치 권한 요청 완료';
            } else if (navigator.geolocation) {
              navigator.geolocation.getCurrentPosition(function () {}, function () {});
              btn.textContent = '위치 확인 요청됨';
            }
          } else if (cardData.action === 'schedule-from-call') {
            if (typeof handlers.onQuickReply === 'function') {
              handlers.onQuickReply('방금 통화 전사 내용으로 일정 잡아줘');
            }
            btn.textContent = '요청 완료';
          } else if (cardData.action === 'call-taxi') {
            var deepLink = 'kakaot://taxi';
            if (window.PulseNative && typeof window.PulseNative.openExternalUrl === 'function') {
              window.PulseNative.openExternalUrl(deepLink);
            } else {
              window.open('https://t.kakao.com', '_blank', 'noopener');
            }
            btn.textContent = '택시 호출 연결됨';
          } else if (cardData.action === 'enable-plugin' && cardData.pluginId) {
            await fetch('/api/plugins/toggle', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ plugin_id: cardData.pluginId, enabled: true }),
            });
            btn.textContent = '켜짐 완료';
            if (window.PulseAppRefresh) window.PulseAppRefresh();
          }
        } catch (_err) {
          btn.disabled = false;
        }
      });
      card.appendChild(btn);
      return card;
    }
    return null;
  }

  function scrollToBottom() {
    if (!containerEl) return;
    containerEl.scrollTop = containerEl.scrollHeight;
  }

  function renderMessages(messages, decisionsById, appState) {
    if (!containerEl) return;
    if (appState) latestAppState = appState;
    var list = messages || [];
    var lastMsg = list.length ? list[list.length - 1] : null;
    var decKeysCount = decisionsById ? Object.keys(decisionsById).length : 0;
    var lastExtra = lastMsg ? (':' + String(lastMsg.thought || '').length + ':' + ((lastMsg.tool_events || []).length)) : '';
    var sig = list.length + '|' + (lastMsg ? (String(lastMsg.id || '') + ':' + String(lastMsg.content || '').length + ':' + String(lastMsg.attached_decision_id || '') + lastExtra) : 'empty') + '|' + decKeysCount;
    if (sig === lastRenderedChatSig && containerEl.children.length > 0) {
      return;
    }
    var prevScrollTop = containerEl.scrollTop;
    var wasNearBottom = !hasRenderedOnce || (containerEl.scrollTop + containerEl.clientHeight >= containerEl.scrollHeight - 48);
    lastRenderedChatSig = sig;
    containerEl.innerHTML = '';
    var lastAssistantIdx = -1;
    for (var j = list.length - 1; j >= 0; j--) {
      if (list[j].role === 'assistant') { lastAssistantIdx = j; break; }
    }
    var hasConversation = false;
    for (var i = 0; i < list.length; i++) {
      var msg = list[i];
      if (msg.role === 'system_event') {
        var sysEl = el('div', 'chat-sys', msg.content || '');
        var sysDec = msg.attached_decision_id && decisionsById ? decisionsById[msg.attached_decision_id] : null;
        if (sysDec && sysDec.approval_status === 'APPROVED' && typeof handlers.onUndo === 'function' && (msg.content || '').indexOf('되돌렸어요') === -1) {
          var sysUndoBtn = el('button', 'chat-appt-btn', '되돌리기');
          sysUndoBtn.type = 'button';
          sysUndoBtn.style.marginLeft = '8px';
          sysUndoBtn.style.padding = '2px 8px';
          sysUndoBtn.style.fontSize = '11px';
          (function (did, btn) {
            btn.addEventListener('click', function () {
              btn.disabled = true;
              btn.textContent = '되돌리는 중...';
              handlers.onUndo(did);
            });
          })(sysDec.id, sysUndoBtn);
          sysEl.appendChild(sysUndoBtn);
        }
        containerEl.appendChild(sysEl);
      } else if (msg.role === 'user') {
        hasConversation = true;
        containerEl.appendChild(el('div', 'chat-user', msg.content || ''));
      } else {
        hasConversation = true;
        var dec = msg.attached_decision_id && decisionsById ? decisionsById[msg.attached_decision_id] : null;
        var prevMsg = i > 0 ? list[i - 1] : null;
        var assistantOpts = {
          prevUser: prevMsg && prevMsg.role === 'user' ? prevMsg : null,
          appState: appState || latestAppState,
          messages: list,
          msgIndex: i
        };
        containerEl.appendChild(buildAssistantMessage(msg, dec, i === lastAssistantIdx, assistantOpts));
      }
    }

    if (!hasConversation) {
      var greet1 = el('div', 'chat-assistant');
      setRichText(greet1, '안녕하세요! **하루**예요. 필요한 일정이나 동선이 있으면 편하게 물어보세요.');
      var stack = el('div', 'chat-assistant-stack');
      stack.appendChild(greet1);
      containerEl.appendChild(stack);
    }
    if (lastAssistantIdx >= 0) {
      setChatInputMode(resolveInputType(list[lastAssistantIdx]));
    } else {
      setChatInputMode('text');
    }
    hasRenderedOnce = true;
    if (wasNearBottom) {
      scrollToBottom();
    } else {
      containerEl.scrollTop = prevScrollTop;
    }
  }

  async function sendStreamMessage(text) {
    var trimmed = String(text || '').trim();
    if (!trimmed || isStreaming) return;
    isStreaming = true;
    setChatInputMode('text');

    if (containerEl) {
      containerEl.appendChild(el('div', 'chat-user', trimmed));
      scrollToBottom();
    }

    var liveStack = el('div', 'chat-assistant-stack');
    var liveTools = [];
    var thinkingWrap = el('div', 'chat-assistant');
    var thinkingDots = el('div', 'chat-thinking-dots', '');
    thinkingDots.appendChild(el('span', '', ''));
    thinkingDots.appendChild(el('span', '', ''));
    thinkingDots.appendChild(el('span', '', ''));
    thinkingWrap.appendChild(thinkingDots);
    liveStack.appendChild(thinkingWrap);

    var sendBtn = document.getElementById('btn-send-chat');
    if (sendBtn) sendBtn.disabled = true;
    if (containerEl) {
      containerEl.appendChild(liveStack);
      scrollToBottom();
    }

    var rawStreamedText = '';
    var doneData = null;

    function sleepMs(ms) {
      return new Promise(function (resolve) { setTimeout(resolve, ms); });
    }

    function stripOptionsLine(text) {
      var lines = String(text || '').split('\n');
      var kept = [];
      var opts = [];
      for (var i = 0; i < lines.length; i++) {
        var t = lines[i].trim();
        if (t.toUpperCase().indexOf('OPTIONS:') === 0) {
          var rest = t.slice(8);
          var parts = rest.split('|');
          for (var j = 0; j < parts.length; j++) {
            var p = parts[j].trim();
            if (p && opts.length < 3) opts.push(p);
          }
        } else if (t.toUpperCase().indexOf('PHONE_CONTROL:') === 0) {
          // strip directive line from visible bubble
        } else if (t.toUpperCase().indexOf('THOUGHT:') === 0) {
          // stripped from the visible bubble; shown separately as '하루의 생각'
        } else if (t.toUpperCase().indexOf('INPUT_TYPE:') === 0) {
          // stripped from the visible bubble; controls numeric input mode
        } else {
          kept.push(lines[i]);
        }
      }
      return { text: kept.join('\n').trim(), options: opts };
    }

    async function renderPacedSegments(fullText, decisionObj, stateObj, serverOptions, serverRouteInfo, evidenceMsg) {
      var parsed = stripOptionsLine(fullText);
      var cleanFullText = parsed.text;
      var optionsToShow = (Array.isArray(serverOptions) && serverOptions.length) ? serverOptions : parsed.options;
      var segs = splitBubbles(cleanFullText);
      if (!segs.length) segs = [cleanFullText || ''];

      for (var i = 0; i < segs.length; i++) {
        if (i > 0) {
          // Pause and show thinking dots before the next paragraph
          if (global.PulseOrb) global.PulseOrb.setOrbState('THINKING', '생각 중');
          liveStack.appendChild(thinkingWrap);
          thinkingWrap.classList.remove('hidden');
          scrollToBottom();
          await sleepMs(520);
        }

        if (global.PulseOrb) global.PulseOrb.setOrbState('STREAMING', '답변 중');
        if (thinkingWrap.parentNode === liveStack) {
          liveStack.removeChild(thinkingWrap);
        }

        var bubble = el('div', 'chat-assistant');
        var txtNode = el('div', 'chat-assistant-text');
        var parsedSegSched = parseInlineScheduleItems(segs[i]);
        if (parsedSegSched) {
          setRichText(txtNode, parsedSegSched.summaryText);
          bubble.appendChild(txtNode);
          var segSchedCard = buildInlineScheduleCard(parsedSegSched.items);
          if (segSchedCard) bubble.appendChild(segSchedCard);
        } else {
          setRichText(txtNode, segs[i]);
          bubble.appendChild(txtNode);
        }

        if (i === segs.length - 1) {
          var evidenceCard = buildEvidenceChatCard(evidenceMsg || { tool_events: liveTools }, decisionObj, {
            userMessage: trimmed,
            appState: stateObj || latestAppState,
            messages: (stateObj && stateObj.chat_messages) || (latestAppState && latestAppState.chat_messages) || []
          });
          if (evidenceCard) bubble.appendChild(evidenceCard);
          if (decisionObj) {
            var card = buildDecisionCard(decisionObj);
            if (card) bubble.appendChild(card);
          } else {
            var quickCard = buildAppointmentQuickCard(fullText, stateObj || latestAppState);
            if (quickCard) bubble.appendChild(quickCard);
          }
          var routeObj = (decisionObj && decisionObj.route_info) || serverRouteInfo || null;
          var routeCard = buildRouteTaskCard(routeObj, cleanFullText, stateObj || latestAppState);
          if (routeCard) bubble.appendChild(routeCard);
          var lambdaCard = buildLambdaInlineUiCard(cleanFullText);
          if (lambdaCard) bubble.appendChild(lambdaCard);
        }

        liveStack.appendChild(bubble);
        if (i === segs.length - 1) {
          var thoughtBubble = buildThoughtBubble(evidenceMsg || { tool_events: liveTools }, decisionObj, cleanFullText);
          if (thoughtBubble) liveStack.appendChild(thoughtBubble);
          var optCard = buildOptionsRow(optionsToShow);
          if (optCard) liveStack.appendChild(optCard);
        }
        scrollToBottom();
        scrollToBottom();
      }
      setChatInputMode(resolveInputType(evidenceMsg, cleanFullText));
    }

    if (global.PulseOrb) global.PulseOrb.setOrbState('THINKING', '생각 중');

    try {
      var response = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: trimmed })
      });
      if (!response.ok || !response.body) {
        throw new Error('HTTP ' + response.status);
      }

      var reader = response.body.getReader();
      var decoder = new TextDecoder('utf-8');
      var buffer = '';
      var streamedDecision = null;

      while (true) {
        var chunk = await reader.read();
        if (chunk.done) break;
        buffer += decoder.decode(chunk.value, { stream: true });
        buffer = buffer.replace(/\r\n/g, '\n');

        var parts = buffer.split('\n\n');
        buffer = parts.pop() || '';

        for (var p = 0; p < parts.length; p++) {
          var block = parts[p].trim();
          if (!block) continue;
          var evtName = 'message';
          var dataLines = [];
          var lines = block.split('\n');
          for (var l = 0; l < lines.length; l++) {
            if (lines[l].indexOf('event:') === 0) {
              evtName = lines[l].slice(6).trim();
            } else if (lines[l].indexOf('data:') === 0) {
              dataLines.push(lines[l].slice(5).trim());
            }
          }
          if (!dataLines.length) continue;
          var data = JSON.parse(dataLines.join('\n'));

          if (evtName === 'tool_start') {
            if (global.PulseOrb) global.PulseOrb.setOrbState('THINKING', '일정 확인 중');
          } else if (evtName === 'tool_end') {
            liveTools.push(data);
            if (global.PulseOrb) global.PulseOrb.setOrbState('THINKING', '근거 확인 중');
          } else if (evtName === 'token') {
            rawStreamedText += data.text || '';
          } else if (evtName === 'decision') {
            streamedDecision = data;
          } else if (evtName === 'done') {
            doneData = data;
          }
        }
      }

      if (doneData && doneData.message && Array.isArray(doneData.options)) {
        lastStreamedOptions = { msgId: doneData.message.id, options: doneData.options };
      }
      var streamedMessage = (doneData && doneData.message) ? doneData.message : { tool_events: liveTools, thought: (doneData && doneData.thought) || '' };
      if (streamedMessage && doneData && doneData.thought && !streamedMessage.thought) {
        streamedMessage.thought = doneData.thought;
      }
      await renderPacedSegments(
        rawStreamedText,
        streamedDecision,
        doneData && doneData.state,
        doneData && doneData.options,
        doneData && doneData.route_info,
        streamedMessage
      );
      if (doneData && doneData.phone_control && liveStack) {
        var paTask = doneData.phone_use_task || null;
        var paGoal = String((doneData.phone_control || (paTask && paTask.goal) || '')).trim();
        var paTaskId = paTask && paTask.id ? String(paTask.id) : '';
        if (paGoal) {
          if (paTaskId) {
            window.PulsePhoneTaskSeen = window.PulsePhoneTaskSeen || {};
            window.PulsePhoneTaskSeen[paTaskId] = true;
          }
          var paWrap = el('div', 'chat-assistant');
          var paCard = el('div', 'chat-appt-card');
          var paHead = el('div', 'chat-appt-head');
          paHead.appendChild(el('span', 'chat-appt-badge', '화면 자동 제어'));
          paHead.appendChild(el('span', 'chat-appt-status', '하루 AI'));
          paCard.appendChild(paHead);
          var paBody = el('div', 'chat-appt-body');
          paBody.appendChild(el('div', 'chat-appt-title', paGoal));
          var paStatus = el('div', 'chat-appt-meta', '휴대폰에서 목표를 수행한 뒤 이 대화로 결과를 이어서 알려줘요.');
          paBody.appendChild(paStatus);
          paCard.appendChild(paBody);
          var paActions = el('div', 'chat-appt-actions');
          var hasNativeStart = !!(window.PulseNative && (typeof window.PulseNative.startPhoneUse === 'function' || typeof window.PulseNative.startPhoneAgent === 'function'));
          if (hasNativeStart) {
            var resMsg =
              typeof window.PulseNative.startPhoneUse === 'function'
                ? window.PulseNative.startPhoneUse(paGoal, paTaskId, 'chat')
                : window.PulseNative.startPhoneAgent(paGoal);
            if (resMsg && resMsg !== 'OK') {
              if (paTaskId && window.PulsePhoneTaskSeen) delete window.PulsePhoneTaskSeen[paTaskId];
              paStatus.textContent = resMsg;
              var permBtn = el('button', 'btn-primary', '권한 켜기');
              permBtn.type = 'button';
              permBtn.addEventListener('click', function () {
                if (window.PulseNative && typeof window.PulseNative.requestPhoneAgentPermissions === 'function') {
                  window.PulseNative.requestPhoneAgentPermissions();
                }
              });
              paActions.appendChild(permBtn);
            } else {
              paStatus.textContent = '휴대폰에서 실행 중이에요. 끝나면 앱으로 돌아와 결과를 이어서 설명해 줄게요.';
              var stopBtn = el('button', 'btn-secondary', '제어 중지');
              stopBtn.type = 'button';
              stopBtn.addEventListener('click', function () {
                if (window.PulseNative && typeof window.PulseNative.stopPhoneAgent === 'function') {
                  window.PulseNative.stopPhoneAgent();
                  paStatus.textContent = '화면 제어를 중지했어요.';
                }
              });
              paActions.appendChild(stopBtn);
            }
          } else {
            paStatus.textContent = 'Android 앱에서 실행하면 실제 휴대폰 화면을 조작할 수 있어요.';
          }
          paCard.appendChild(paActions);
          paWrap.appendChild(paCard);
          liveStack.appendChild(paWrap);
          scrollToBottom();
        }
      }
      if (doneData && typeof handlers.onStreamDone === 'function') {
        handlers.onStreamDone(doneData.state, streamedDecision || doneData.decision);
      }
    } catch (err) {
      if (thinkingWrap.parentNode === liveStack) liveStack.removeChild(thinkingWrap);
      var errBubble = el('div', 'chat-assistant');
      errBubble.appendChild(el('div', 'chat-assistant-text', '요청 처리 중 오류가 발생했습니다: ' + err.message));
      liveStack.appendChild(errBubble);
      if (global.PulseOrb) global.PulseOrb.setOrbState('IDLE');
    } finally {
      isStreaming = false;
      if (sendBtn) sendBtn.disabled = false;
      scrollToBottom();
    }
  }

  async function sendImageMessage(imgObj, captionText) {
    if (!imgObj || !imgObj.file || isStreaming) return;
    isStreaming = true;
    var caption = String(captionText || '').trim();
    if (containerEl) {
      var userBubble = el('div', 'chat-user');
      if (imgObj.dataUrl) {
        var imgEl = document.createElement('img');
        imgEl.className = 'chat-user-img';
        imgEl.src = imgObj.dataUrl;
        imgEl.alt = imgObj.name || '업로드 이미지';
        userBubble.appendChild(imgEl);
      }
      if (caption) {
        userBubble.appendChild(el('div', '', caption));
      } else {
        userBubble.appendChild(el('div', '', '사진을 보냈어요'));
      }
      containerEl.appendChild(userBubble);
      scrollToBottom();
    }
    var sendBtn = document.getElementById('btn-send-chat');
    if (sendBtn) sendBtn.disabled = true;
    try {
      var fd = new FormData();
      fd.append('file', imgObj.file);
      if (caption) fd.append('caption', caption);
      var resp = await fetch('/api/plugins/campus/screenshot', { method: 'POST', body: fd });
      var data = await resp.json();
      if (data && data.state) {
        latestAppState = data.state;
        if (typeof handlers.onStreamDone === 'function') {
          handlers.onStreamDone(data);
        }
      }
    } catch (err) {
      if (containerEl) {
        var errBubble = el('div', 'chat-assistant');
        errBubble.appendChild(el('div', 'chat-assistant-text', '이미지 업로드 중 오류가 발생했어요: ' + err.message));
        containerEl.appendChild(errBubble);
      }
    } finally {
      isStreaming = false;
      if (sendBtn) sendBtn.disabled = false;
      scrollToBottom();
    }
  }

  function init(opts) {
    handlers = opts || {};
    containerEl = document.getElementById('chat-messages');
    var inp = document.getElementById('chat-input');
    if (inp && !inp._numericModeBound) {
      inp._numericModeBound = true;
      inp.addEventListener('beforeinput', function (e) {
        if (inp.getAttribute('data-input-mode') !== 'number') return;
        if (e.data && /[^0-9]/.test(e.data)) e.preventDefault();
      });
      inp.addEventListener('input', function () {
        if (inp.getAttribute('data-input-mode') !== 'number') return;
        var digits = inp.value.replace(/[^0-9]/g, '');
        if (digits !== inp.value) inp.value = digits;
      });
    }
  }

  global.PulseChat = {
    init: init,
    renderMessages: renderMessages,
    sendStreamMessage: sendStreamMessage,
    sendImageMessage: sendImageMessage,
    focusNumericInput: focusNumberInput,
    isStreaming: function () {
      return isStreaming;
    }
  };
})(window);
