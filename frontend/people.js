(function () {
  'use strict';

  var AUTH_TOKEN_KEY = 'haru_auth_token';

  var REL_META = {
    family: { label: '가족' },
    partner: { label: '연인' },
    friend: { label: '친구' },
    coworker: { label: '직장' },
    school: { label: '학교·동아리' },
    group: { label: '모임' },
    service: { label: '서비스' },
    unknown: { label: '미분류' }
  };

  var FILTERS = [
    { key: 'all', label: '전체' },
    { key: 'family', label: '가족' },
    { key: 'partner', label: '연인' },
    { key: 'friend', label: '친구' },
    { key: 'coworker', label: '직장' },
    { key: 'school', label: '학교·동아리' },
    { key: 'group', label: '모임' },
    { key: 'service', label: '서비스' }
  ];

  var hooks = {
    onToast: function () {},
    onNavigate: function () {}
  };

  var data = {
    people: [],
    updated_at: ''
  };

  var view = {
    loading: false,
    error: '',
    loadedOnce: false,
    lastLoadedAt: 0,
    filter: 'all',
    query: '',
    resolve: null,
    resolveLoading: false,
    resolveSeq: 0,
    openId: ''
  };

  var searchTimer = null;
  var resolveAbort = null;

  function esc(val) {
    return String(val == null ? '' : val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function getToken() {
    try { return localStorage.getItem(AUTH_TOKEN_KEY) || ''; } catch (_e) { return ''; }
  }

  async function req(url, signal) {
    var headers = new Headers();
    var tok = getToken();
    if (tok) headers.set('Authorization', 'Bearer ' + tok);
    var opts = { headers: headers };
    if (signal) opts.signal = signal;
    var res = await fetch(url, opts);
    var json = null;
    try { json = await res.json(); } catch (_e) { json = null; }
    if (!res.ok) {
      var detail = json && (typeof json.detail === 'string' ? json.detail : (json.detail && json.detail.message));
      var err = new Error(detail || ('HTTP ' + res.status));
      err.status = res.status;
      throw err;
    }
    return json || {};
  }

  function todayStr() {
    var d = new Date();
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }

  function formatWhen(iso) {
    var s = String(iso || '').trim();
    if (!s) return '';
    if (s.slice(0, 10) === todayStr()) return '오늘';
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
    if (m) return parseInt(m[2], 10) + '.' + parseInt(m[3], 10);
    return '';
  }

  function relType(person) {
    var t = person && person.relationship && person.relationship.type;
    return REL_META[t] ? t : 'unknown';
  }

  function relLabel(person) {
    var rel = (person && person.relationship) || {};
    return String(rel.label || (REL_META[relType(person)] || REL_META.unknown).label);
  }

  function toneClass(type) {
    return 'tone-' + (REL_META[type] ? type : 'unknown');
  }

  function initial(name) {
    var s = String(name || '').trim();
    return s ? s.charAt(0).toUpperCase() : '?';
  }

  function norm(value) {
    return String(value || '').trim().toLowerCase();
  }

  function aliasesFor(person) {
    var seen = {};
    seen[norm(person && person.display_name)] = true;
    var out = [];
    ((person && person.aliases) || []).forEach(function (alias) {
      var raw = String(alias || '').trim();
      var key = norm(raw);
      if (!key || seen[key]) return;
      seen[key] = true;
      out.push(raw);
    });
    return out;
  }

  function breakdown(people) {
    var counts = {};
    (people || []).forEach(function (person) {
      var t = relType(person);
      counts[t] = (counts[t] || 0) + 1;
    });
    var parts = [];
    FILTERS.forEach(function (f) {
      if (f.key !== 'all' && counts[f.key]) parts.push(f.label + ' ' + counts[f.key]);
    });
    if (counts.unknown) parts.push('미분류 ' + counts.unknown);
    return parts;
  }

  function roomLine(person) {
    var rooms = (person && person.rooms) || [];
    if (!rooms.length) return '';
    var parts = rooms.slice(0, 2).map(function (room) {
      return String(room.room_title || '') + (room.is_group ? ' (단체)' : '');
    });
    if (rooms.length > 2) parts.push('+' + (rooms.length - 2));
    return parts.join(' · ');
  }

  function matchReason(matchedOn, matchedValue) {
    var value = matchedValue ? '‘' + matchedValue + '’' : '';
    if (matchedOn === 'exact') return value ? value + '와 정확히 일치해요' : '이름이 정확히 일치해요';
    if (matchedOn === 'stem') return value ? '별칭 ' + value + '로 찾았어요' : '별칭으로 찾았어요';
    if (matchedOn === 'substring') return value ? '호칭 ' + value + '로 찾았어요' : '호칭에서 찾았어요';
    if (matchedOn === 'mentioned') return value ? '문장 속 ' + value + '로 찾았어요' : '문장 속에서 찾았어요';
    if (matchedOn === 'fuzzy') return '비슷한 이름으로 찾았어요';
    if (matchedOn === 'relationship') return value ? value + ' 관계로 찾았어요' : '관계를 보고 찾았어요';
    return '이름을 보고 찾았어요';
  }

  function personCard(person) {
    var type = relType(person);
    var tone = toneClass(type);
    var label = relLabel(person);
    var aliases = aliasesFor(person);
    var rooms = (person && person.rooms) || [];
    var facts = ((person && person.memory_facts) || []).filter(Boolean).slice(0, 5);
    var last = formatWhen(person && person.last_interaction_at);
    var isOpen = view.openId && person && view.openId === person.id;
    var rel = (person && person.relationship) || {};
    var guidance = rel && rel.assistance && rel.assistance.guidance ? String(rel.assistance.guidance) : '';
    var aliasLine = aliases.length
      ? '<span class="person-alias-line">별칭 ' + esc(aliases.slice(0, 3).join(' · ')) + '</span>'
      : '';
    var roomNames = roomLine(person);
    if (roomNames && norm(roomNames) === norm(person && person.display_name)) {
      roomNames = '';
    }
    var manualNote = rel.source === 'manual'
      ? '<span class="person-badge-note">직접 설정</span>'
      : '';

    var roomsHtml = rooms.length
      ? rooms.map(function (room) {
          var metaParts = [];
          var count = Number(room.message_count || 0);
          if (count) metaParts.push(count + '개');
          var when = formatWhen(room.last_message_at);
          if (when) metaParts.push(when);
          var lastMessage = String(room.last_message || '').trim();
          return (
            '<div class="person-room-row">' +
              '<span class="person-room-tag' + (room.is_group ? ' is-group' : '') + '">' +
                (room.is_group ? '단체' : '1:1') +
              '</span>' +
              '<div class="person-room-copy">' +
                '<span class="person-room-name">' + esc(room.room_title || '') + '</span>' +
                (lastMessage ? '<span class="person-room-last">' + esc(lastMessage) + '</span>' : '') +
              '</div>' +
              (metaParts.length
                ? '<span class="person-room-meta">' + esc(metaParts.join(' · ')) + '</span>'
                : '') +
            '</div>'
          );
        }).join('')
      : '<div class="person-room-empty">아직 기록된 방이 없어요.</div>';

    var factsHtml = facts.length
      ? facts.map(function (fact) {
          return '<div class="person-memory-item">' + esc(fact) + '</div>';
        }).join('')
      : '';

    var guidanceHtml = guidance
      ? '<div class="person-guidance"><span class="person-guidance-title">이렇게 도와드려요</span><p>' + esc(guidance) + '</p></div>'
      : '';

    return (
      '<details class="person-card" data-person-id="' + esc(person.id || '') + '" data-relation="' + esc(type) + '"' + (isOpen ? ' open' : '') + '>' +
        '<summary class="person-summary">' +
          '<span class="person-avatar ' + tone + '">' + esc(initial(person.display_name)) + '</span>' +
          '<span class="person-main">' +
            '<span class="person-top-line">' +
              '<span class="person-name">' + esc(person.display_name || '이름 없음') + '</span>' +
              '<span class="person-rel-badge ' + tone + '">' + esc(label) + '</span>' +
              manualNote +
            '</span>' +
            aliasLine +
            (roomNames ? '<span class="person-room-line">' + esc(roomNames) + '</span>' : '') +
          '</span>' +
          (last ? '<span class="person-last">' + esc(last) + '</span>' : '') +
          '<span class="person-chevron" aria-hidden="true">›</span>' +
        '</summary>' +
        '<div class="person-body">' +
          '<div class="person-stats">' +
            '<div class="person-stat"><span>최근 대화</span><strong>' + esc(last || '—') + '</strong></div>' +
            '<div class="person-stat"><span>함께한 방</span><strong>' + rooms.length + '개</strong></div>' +
            '<div class="person-stat"><span>나눈 대화</span><strong>' + Number(person.message_count || 0) + '개</strong></div>' +
          '</div>' +
          '<div class="person-section">' +
            '<div class="person-section-title">함께한 방</div>' +
            '<div class="person-room-list">' + roomsHtml + '</div>' +
          '</div>' +
          (factsHtml
            ? '<div class="person-section"><div class="person-section-title">기억해둔 것</div><div class="person-memory-list">' + factsHtml + '</div></div>'
            : '') +
        '</div>' +
      '</details>'
    );
  }

  function renderEntry() {
    var titleEl = document.getElementById('people-entry-title');
    var summaryEl = document.getElementById('people-entry-summary');
    var previewEl = document.getElementById('people-entry-preview');
    var people = data.people || [];

    if (titleEl) {
      titleEl.textContent = people.length
        ? people.length + '명의 사람을 기억하고 있어요'
        : '아직 정리된 사람이 없어요';
    }
    var parts = breakdown(people);
    if (summaryEl) {
      summaryEl.textContent = people.length
        ? (parts.length ? parts.join(' · ') : '대화에서 기억한 사람들을 모아뒀어요')
        : '대화에 자주 등장하는 사람들을 모아뒀어요';
    }
    if (!previewEl) return;
    if (!people.length) {
      previewEl.innerHTML = '<span class="people-entry-hint">알림이 쌓이면 여기에 사람들이 정리돼요</span>';
      return;
    }
    var shown = people.slice(0, 5);
    var avatars = shown.map(function (person) {
      return '<span class="person-avatar ' + toneClass(relType(person)) + '" title="' + esc(person.display_name) + '">' + esc(initial(person.display_name)) + '</span>';
    }).join('');
    if (people.length > shown.length) {
      avatars += '<span class="people-avatar-more sm">+' + (people.length - shown.length) + '</span>';
    }
    var tags = parts.slice(0, 4).map(function (part) {
      return '<span class="people-entry-tag">' + esc(part) + '</span>';
    }).join('');
    previewEl.innerHTML =
      '<div class="people-entry-avatars">' + avatars + '</div>' +
      (tags ? '<div class="people-entry-tags">' + tags + '</div>' : '');
  }

  function renderHero() {
    var countEl = document.getElementById('people-count');
    var summaryEl = document.getElementById('people-summary');
    var stackEl = document.getElementById('people-avatar-stack');
    var people = data.people || [];

    if (countEl) {
      countEl.textContent = view.loading && !people.length ? '—' : String(people.length);
    }
    if (summaryEl) {
      if (view.loading && !people.length) {
        summaryEl.textContent = '정리하는 중…';
      } else if (!people.length) {
        summaryEl.textContent = '아직 정리된 인물이 없어요';
      } else {
        var parts = breakdown(people);
        summaryEl.textContent = parts.length ? parts.join(' · ') : people.length + '명의 사람을 기억하고 있어요';
      }
    }
    if (!stackEl) return;
    if (!people.length) {
      stackEl.innerHTML = '';
      return;
    }
    var shown = people.slice(0, 6);
    var html = shown.map(function (person) {
      return '<span class="person-avatar ' + toneClass(relType(person)) + '" title="' + esc(person.display_name) + '">' + esc(initial(person.display_name)) + '</span>';
    }).join('');
    if (people.length > shown.length) {
      html += '<span class="people-avatar-more">+' + (people.length - shown.length) + '</span>';
    }
    stackEl.innerHTML = html;
  }

  function renderFilterRow() {
    var row = document.getElementById('people-filter-row');
    if (!row) return;
    var counts = { all: (data.people || []).length };
    (data.people || []).forEach(function (person) {
      var t = relType(person);
      counts[t] = (counts[t] || 0) + 1;
    });
    if (view.filter !== 'all' && !counts[view.filter]) view.filter = 'all';
    var filters = FILTERS.filter(function (f) {
      return f.key === 'all' || counts[f.key];
    });
    if (counts.unknown) filters.push({ key: 'unknown', label: '미분류' });
    row.innerHTML = filters.map(function (f) {
      var count = f.key === 'all' ? counts.all : (counts[f.key] || 0);
      var active = view.filter === f.key;
      return (
        '<button type="button" class="people-filter-chip' + (active ? ' is-active' : '') + '"' +
          ' data-people-filter="' + esc(f.key) + '"' +
          ' role="tab" aria-selected="' + (active ? 'true' : 'false') + '">' +
          esc(f.label) + '<span class="people-filter-count">' + count + '</span>' +
        '</button>'
      );
    }).join('');
  }

  function renderResolveBox() {
    var box = document.getElementById('people-resolve-box');
    if (!box) return;
    var q = view.query.trim();
    if (!q) {
      box.classList.add('hidden');
      box.innerHTML = '';
      return;
    }
    box.classList.remove('hidden');
    if (view.resolveLoading || !view.resolve) {
      box.innerHTML = '<div class="people-resolve-loading">찾아보는 중…</div>';
      return;
    }
    var rr = view.resolve;
    if (rr.error) {
      box.innerHTML = '<div class="people-resolve-empty">찾지 못했어요. 잠시 후 다시 시도해 주세요.</div>';
      return;
    }
    if (rr.resolved) {
      var person = rr.resolved;
      var candidates = rr.candidates || [];
      var matched = null;
      for (var i = 0; i < candidates.length; i++) {
        if (candidates[i] && candidates[i].person && candidates[i].person.id === person.id) {
          matched = candidates[i];
          break;
        }
      }
      if (!matched && candidates.length) matched = candidates[0];
      var sub = matchReason(matched && matched.matched_on, matched && matched.matched_value);
      box.innerHTML =
        '<div class="people-resolve-hit">' +
          '<span class="person-avatar sm ' + toneClass(relType(person)) + '">' + esc(initial(person.display_name)) + '</span>' +
          '<div class="people-resolve-copy">' +
            '<strong>' + esc(person.display_name) + '</strong>' +
            '<span>' + esc(sub) + ' · ' + esc(relLabel(person)) + '</span>' +
          '</div>' +
          '<button type="button" class="mini-copy-btn" data-people-focus="' + esc(person.id || '') + '">열어보기</button>' +
        '</div>';
      return;
    }
    var list = rr.candidates || [];
    if (list.length) {
      box.innerHTML =
        '<div class="people-resolve-title">이 중 누구인가요?</div>' +
        '<div class="people-resolve-candidates">' +
          list.slice(0, 6).map(function (candidate) {
            var p = candidate.person || {};
            return (
              '<button type="button" class="people-candidate-chip" data-people-focus="' + esc(p.id || '') + '">' +
                '<span class="person-avatar xs ' + toneClass(relType(p)) + '">' + esc(initial(p.display_name)) + '</span>' +
                '<span>' + esc(p.display_name || '') + '</span>' +
              '</button>'
            );
          }).join('') +
        '</div>';
      return;
    }
    box.innerHTML = '<div class="people-resolve-empty">일치하는 인물을 찾지 못했어요. 다른 호칭으로 불러보세요.</div>';
  }

  function visiblePeople() {
    var people = data.people || [];
    var q = view.query.trim();
    if (q) {
      var rr = view.resolve;
      if (!rr || rr.error) return [];
      var out = [];
      var seen = {};
      function push(person) {
        if (!person || !person.id || seen[person.id]) return;
        seen[person.id] = true;
        out.push(person);
      }
      if (rr.resolved) push(rr.resolved);
      (rr.candidates || []).forEach(function (candidate) {
        if (candidate && candidate.person) push(candidate.person);
      });
      return out;
    }
    if (view.filter !== 'all') {
      return people.filter(function (person) { return relType(person) === view.filter; });
    }
    return people;
  }

  function renderList() {
    var listEl = document.getElementById('people-list');
    var listEl = document.getElementById('people-list');
    if (listEl) {
      listEl.addEventListener('toggle', function (event) {
        var card = event.target;
        if (!card || !card.classList || !card.classList.contains('person-card')) return;
        var pid = card.getAttribute('data-person-id') || '';
        if (card.open) {
          view.openId = pid;
        } else if (view.openId === pid) {
          view.openId = '';
        }
      }, true);
    }

    var stateEl = document.getElementById('people-state');
    if (!listEl || !stateEl) return;
    var people = data.people || [];

    if (view.loading && !people.length) {
      listEl.innerHTML = '';
      stateEl.classList.remove('hidden');
      stateEl.innerHTML = '<strong>사람들을 정리하는 중…</strong><span>채팅방 폴더와 기억을 합치는 중이에요.</span>';
      return;
    }
    if (view.error && !people.length) {
      listEl.innerHTML = '';
      stateEl.classList.remove('hidden');
      stateEl.innerHTML =
        '<strong>인간관계를 불러오지 못했어요</strong>' +
        '<span>' + esc(view.error) + '</span>' +
        '<button type="button" class="mini-copy-btn" data-people-retry="1">다시 시도</button>';
      return;
    }

    var items = visiblePeople();
    if (!items.length) {
      listEl.innerHTML = '';
      stateEl.classList.remove('hidden');
      var q = view.query.trim();
      if (q) {
        if (view.resolveLoading || !view.resolve) {
          stateEl.innerHTML = '<strong>찾아보는 중…</strong><span>관계와 별칭에서 찾고 있어요.</span>';
        } else {
          stateEl.innerHTML = '<strong>일치하는 인물이 없어요</strong><span>이름이나 별칭을 다시 입력해보세요.</span>';
        }
      } else if (!people.length) {
        stateEl.innerHTML = '<strong>아직 정리된 사람이 없어요</strong><span>알림이 쌓이면 대화별로 정리해둘게요.</span>';
      } else {
        stateEl.innerHTML = '<strong>이 관계에 해당하는 사람이 없어요</strong><span>다른 필터를 선택해보세요.</span>';
      }
      return;
    }
    stateEl.classList.add('hidden');
    stateEl.innerHTML = '';
    listEl.innerHTML = items.map(personCard).join('');
  }

  function syncSearchClear() {
    var clearBtn = document.getElementById('people-search-clear');
    if (!clearBtn) return;
    clearBtn.classList.toggle('hidden', !view.query.trim());
  }

  function renderAll() {
    syncSearchClear();
    renderHero();
    renderFilterRow();
    renderResolveBox();
    renderList();
  }

  async function loadPeople(force) {
    view.loading = true;
    view.error = '';
    if (!data.people.length) renderAll();
    try {
      var res = await req(force ? '/api/people?refresh=true' : '/api/people');
      data.people = Array.isArray(res.people) ? res.people : [];
      data.updated_at = res.updated_at || '';
      view.loading = false;
      view.loadedOnce = true;
      view.lastLoadedAt = Date.now();
      renderAll();
      renderEntry();
      if (force && hooks.onToast) hooks.onToast('인간관계를 새로 정리했어요.');
    } catch (err) {
      view.loading = false;
      view.error = (err && err.message) || '불러오지 못했어요';
      renderAll();
      if (force && hooks.onToast) hooks.onToast('인간관계를 불러오지 못했어요.');
    }
  }

  async function runResolve(query) {
    var seq = ++view.resolveSeq;
    if (resolveAbort) {
      try { resolveAbort.abort(); } catch (_e) {}
      resolveAbort = null;
    }
    if (typeof AbortController === 'function') {
      resolveAbort = new AbortController();
    }
    view.resolveLoading = true;
    try {
      var res = await req(
        '/api/people/resolve?q=' + encodeURIComponent(query) + '&limit=8',
        resolveAbort ? resolveAbort.signal : null
      );
      if (seq !== view.resolveSeq) return;
      view.resolve = res || {};
      view.resolveLoading = false;
      renderResolveBox();
      renderList();
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      if (seq !== view.resolveSeq) return;
      view.resolve = {
        resolved: null,
        candidates: [],
        error: (err && err.message) || '검색 실패'
      };
      view.resolveLoading = false;
      renderResolveBox();
      renderList();
    }
  }

  function onSearchInput() {
    var input = document.getElementById('people-search-input');
    view.query = input ? input.value : '';
    view.openId = '';
    clearTimeout(searchTimer);
    view.resolveSeq++;
    syncSearchClear();
    if (!view.query.trim()) {
      if (resolveAbort) {
        try { resolveAbort.abort(); } catch (_e) {}
        resolveAbort = null;
      }
      view.resolve = null;
      view.resolveLoading = false;
      renderResolveBox();
      renderList();
      return;
    }
    view.resolveLoading = true;
    renderResolveBox();
    var q = view.query.trim();
    searchTimer = setTimeout(function () { runResolve(q); }, 200);
  }

  function scrollPeopleTop() {
    var scroller = document.querySelector('#view-people .people-scroll');
    if (scroller) scroller.scrollTop = 0;
  }

  function clearSearch() {
    var input = document.getElementById('people-search-input');
    if (input) input.value = '';
    clearTimeout(searchTimer);
    if (resolveAbort) {
      try { resolveAbort.abort(); } catch (_e) {}
      resolveAbort = null;
    }
    view.resolveSeq++;
    view.query = '';
    view.resolve = null;
    view.resolveLoading = false;
    view.openId = '';
    scrollPeopleTop();
    renderAll();
  }

  function focusPerson(personId) {
    if (!personId) return;
    view.openId = personId;
    var target = null;
    var cards = document.querySelectorAll('#people-list .person-card');
    for (var i = 0; i < cards.length; i++) {
      var isMatch = cards[i].getAttribute('data-person-id') === personId;
      if (isMatch) {
        target = cards[i];
        cards[i].open = true;
      } else if (cards[i].open) {
        cards[i].open = false;
      }
    }
    if (!target) {
      renderList();
      var rebuilt = document.querySelectorAll('#people-list .person-card');
      for (var j = 0; j < rebuilt.length; j++) {
        if (rebuilt[j].getAttribute('data-person-id') === personId) {
          target = rebuilt[j];
          target.open = true;
          break;
        }
      }
    }
    if (target && target.scrollIntoView) {
      target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }

  function openView() {
    scrollPeopleTop();
    renderAll();
    if (!view.loadedOnce || (Date.now() - view.lastLoadedAt > 10000)) {
      loadPeople(false);
    }
  }

  async function refreshSummary() {
    try {
      var res = await req('/api/people');
      data.people = Array.isArray(res.people) ? res.people : [];
      data.updated_at = res.updated_at || '';
      view.loadedOnce = true;
      view.lastLoadedAt = Date.now();
      renderEntry();
      var viewEl = document.getElementById('view-people');
      if (viewEl && !viewEl.classList.contains('hidden')) renderAll();
    } catch (_e) {
      var titleEl = document.getElementById('people-entry-title');
      if (titleEl) titleEl.textContent = '인간관계를 불러오지 못했어요';
    }
  }

  function init(opts) {
    if (opts) hooks = Object.assign({}, hooks, opts);

    var openBtn = document.getElementById('btn-open-people');
    if (openBtn) {
      openBtn.addEventListener('click', function () { hooks.onNavigate('people'); });
    }
    var backBtn = document.getElementById('btn-people-back');
    if (backBtn) {
      backBtn.addEventListener('click', function () { hooks.onNavigate('user', true); });
    }
    var refreshBtn = document.getElementById('btn-people-refresh');
    if (refreshBtn) {
      refreshBtn.addEventListener('click', function () { loadPeople(true); });
    }
    var searchInput = document.getElementById('people-search-input');
    if (searchInput) {
      searchInput.addEventListener('input', onSearchInput);
      searchInput.addEventListener('keydown', function (event) {
        if (event.key === 'Escape') clearSearch();
      });
    }
    var clearBtn = document.getElementById('people-search-clear');
    if (clearBtn) clearBtn.addEventListener('click', clearSearch);

    var filterRow = document.getElementById('people-filter-row');
    if (filterRow) {
      filterRow.addEventListener('click', function (event) {
        var btn = event.target && event.target.closest ? event.target.closest('[data-people-filter]') : null;
        if (!btn) return;
        var key = btn.getAttribute('data-people-filter') || 'all';
        var hadQuery = Boolean(view.query.trim());
        if (hadQuery) {
          var input = document.getElementById('people-search-input');
          if (input) input.value = '';
          clearTimeout(searchTimer);
          view.resolveSeq++;
          view.query = '';
          view.resolve = null;
          view.resolveLoading = false;
        }
        view.filter = key;
        view.openId = '';
        renderAll();
      });
    }

    var resolveBox = document.getElementById('people-resolve-box');
    if (resolveBox) {
      resolveBox.addEventListener('click', function (event) {
        var btn = event.target && event.target.closest ? event.target.closest('[data-people-focus]') : null;
        if (!btn) return;
        focusPerson(btn.getAttribute('data-people-focus') || '');
      });
    }

    var listEl = document.getElementById('people-list');
    if (listEl) {
      listEl.addEventListener('toggle', function (event) {
        var card = event.target;
        if (!card || !card.classList || !card.classList.contains('person-card')) return;
        var pid = card.getAttribute('data-person-id') || '';
        if (card.open) {
          view.openId = pid;
        } else if (view.openId === pid) {
          view.openId = '';
        }
      }, true);
    }

    var stateEl = document.getElementById('people-state');
    if (stateEl) {
      stateEl.addEventListener('click', function (event) {
        var btn = event.target && event.target.closest ? event.target.closest('[data-people-retry]') : null;
        if (btn) loadPeople(false);
      });
    }
  }

  window.HaruPeople = {
    init: init,
    open: openView,
    refreshSummary: refreshSummary
  };
})();
