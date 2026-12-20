(function (global) {
  'use strict';

  var pickerMap = null;
  var pickerMarker = null;
  var pickerPlaces = [];
  var pickerSelected = null;
  var pickerCallback = null;
  var searchTimer = null;
  var initialized = false;

  function esc(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function ensureSdk() {
    if (global.naver && global.naver.maps) return Promise.resolve(true);
    if (typeof global.ensureNaverMapsSdk === 'function') {
      return global.ensureNaverMapsSdk((global.__pulserouteNcpId) || 'oy5wk5z3up');
    }
    return new Promise(function (resolve) {
      var existing = document.querySelector('script[src*="oapi.map.naver.com"]');
      if (existing) {
        existing.addEventListener('load', function () {
          resolve(!!(global.naver && global.naver.maps));
        });
        existing.addEventListener('error', function () { resolve(false); });
        return;
      }
      var s = document.createElement('script');
      s.src = 'https://oapi.map.naver.com/openapi/v3/maps.js?ncpKeyId=' + encodeURIComponent(global.__pulserouteNcpId || 'oy5wk5z3up');
      s.async = true;
      s.onload = function () { resolve(!!(global.naver && global.naver.maps)); };
      s.onerror = function () { resolve(false); };
      document.head.appendChild(s);
    });
  }

  function renderMapCenter(lat, lng, label) {
    var mapEl = document.getElementById('naver-picker-map');
    if (!mapEl) return;
    ensureSdk().then(function (ok) {
      if (!ok || !global.naver || !global.naver.maps) {
        mapEl.innerHTML = '<div class="naver-picker-map-fallback">네이버 지도를 불러오지 못했어요</div>';
        return;
      }
      var pos = new global.naver.maps.LatLng(Number(lat) || 36.8195, Number(lng) || 127.1563);
      if (!pickerMap || pickerMap.getElement() !== mapEl) {
        mapEl.innerHTML = '';
        pickerMap = new global.naver.maps.Map(mapEl, {
          center: pos,
          zoom: 16,
          zoomControl: false,
          scaleControl: false,
          logoControl: false,
          mapDataControl: false
        });
      } else {
        pickerMap.setCenter(pos);
        pickerMap.setZoom(16);
        setTimeout(function () {
          try { global.naver.maps.Event.trigger(pickerMap, 'resize'); } catch (_e) {}
        }, 60);
      }

      if (pickerMarker) {
        try { pickerMarker.setMap(null); } catch (_e) {}
      }
      var safeLabel = esc(label || '선택한 위치');
      pickerMarker = new global.naver.maps.Marker({
        position: pos,
        map: pickerMap,
        icon: {
          content:
            '<div class="naver-picker-pin">' +
              '<div class="naver-picker-pin-label">' + safeLabel + '</div>' +
              '<div class="naver-picker-pin-dot"></div>' +
            '</div>',
          anchor: new global.naver.maps.Point(10, 42)
        }
      });
    });
  }

  function updateConfirmBar() {
    var confirmBtn = document.getElementById('btn-naver-picker-confirm');
    var selectedName = document.getElementById('naver-picker-selected-name');
    var selectedAddr = document.getElementById('naver-picker-selected-addr');
    if (pickerSelected) {
      if (selectedName) selectedName.textContent = pickerSelected.name || '';
      if (selectedAddr) selectedAddr.textContent = pickerSelected.address || pickerSelected.road_address || pickerSelected.category || '';
      if (confirmBtn) confirmBtn.disabled = false;
    } else {
      if (selectedName) selectedName.textContent = '위치를 검색해 선택해 주세요';
      if (selectedAddr) selectedAddr.textContent = '';
      if (confirmBtn) confirmBtn.disabled = true;
    }
  }

  function selectPlace(place, index) {
    pickerSelected = place;
    updateConfirmBar();
    var list = document.getElementById('naver-picker-results');
    if (list) {
      list.querySelectorAll('.naver-picker-item').forEach(function (btn, idx) {
        btn.classList.toggle('is-selected', idx === index);
      });
    }
    if (place && place.lat != null && place.lng != null) {
      renderMapCenter(place.lat, place.lng, place.name);
    }
  }

  function renderResults(places, errorMsg) {
    var list = document.getElementById('naver-picker-results');
    if (!list) return;
    pickerPlaces = Array.isArray(places) ? places : [];
    list.innerHTML = '';
    if (errorMsg) {
      list.innerHTML = '<div class="naver-picker-empty">' + esc(errorMsg) + '</div>';
      return;
    }
    if (!pickerPlaces.length) {
      list.innerHTML = '<div class="naver-picker-empty">검색 결과가 없어요. 다른 키워드로 찾아보세요.</div>';
      return;
    }
    pickerPlaces.forEach(function (place, idx) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'naver-picker-item' + (idx === 0 ? ' is-selected' : '');
      var addrParts = [];
      if (place.category) addrParts.push(place.category);
      if (place.address || place.road_address) addrParts.push(place.address || place.road_address);
      btn.innerHTML =
        '<div class="naver-picker-item-name">' + esc(place.name || '') + '</div>' +
        '<div class="naver-picker-item-addr">' + esc(addrParts.join(' · ')) + '</div>';
      btn.addEventListener('click', function () {
        selectPlace(place, idx);
      });
      list.appendChild(btn);
    });
    selectPlace(pickerPlaces[0], 0);
  }

  async function performSearch(query) {
    var q = String(query || '').trim();
    var list = document.getElementById('naver-picker-results');
    if (q.length < 2) {
      if (list) list.innerHTML = '<div class="naver-picker-empty">장소나 주소를 2글자 이상 입력해 주세요.</div>';
      return;
    }
    if (list) list.innerHTML = '<div class="naver-picker-empty">네이버 지도에서 검색 중…</div>';
    try {
      var res = await fetch('/api/places?q=' + encodeURIComponent(q), { credentials: 'same-origin' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      var data = await res.json();
      renderResults(data.places || [], '');
    } catch (_e) {
      renderResults([], '검색에 실패했어요. 잠시 후 다시 시도해 주세요.');
    }
  }

  function closePicker() {
    var backdrop = document.getElementById('naver-place-picker-backdrop');
    if (!backdrop) return;
    backdrop.classList.remove('is-open');
    setTimeout(function () {
      if (!backdrop.classList.contains('is-open')) backdrop.classList.add('hidden');
    }, 220);
  }

  function bindEvents() {
    if (initialized) return;
    initialized = true;
    var backdrop = document.getElementById('naver-place-picker-backdrop');
    var closeBtn = document.getElementById('btn-close-naver-picker');
    var searchForm = document.getElementById('naver-picker-form');
    var searchInput = document.getElementById('naver-picker-search');
    var confirmBtn = document.getElementById('btn-naver-picker-confirm');

    if (closeBtn) closeBtn.addEventListener('click', closePicker);
    if (backdrop) {
      backdrop.addEventListener('click', function (e) {
        if (e.target === backdrop) closePicker();
      });
    }
    if (searchForm) {
      searchForm.addEventListener('submit', function (e) {
        e.preventDefault();
        if (searchInput) performSearch(searchInput.value);
      });
    }
    if (searchInput) {
      searchInput.addEventListener('input', function () {
        clearTimeout(searchTimer);
        var val = searchInput.value;
        searchTimer = setTimeout(function () {
          performSearch(val);
        }, 280);
      });
    }
    if (confirmBtn) {
      confirmBtn.addEventListener('click', function () {
        if (!pickerSelected) return;
        var chosen = pickerSelected;
        closePicker();
        if (typeof pickerCallback === 'function') {
          pickerCallback(chosen);
        }
      });
    }
  }

  global.openNaverPlacePicker = function (opts) {
    opts = opts || {};
    bindEvents();
    var backdrop = document.getElementById('naver-place-picker-backdrop');
    if (!backdrop) return;
    pickerCallback = typeof opts.onSelect === 'function' ? opts.onSelect : null;
    pickerSelected = null;
    updateConfirmBar();

    var titleEl = document.getElementById('naver-picker-title');
    if (titleEl) titleEl.textContent = opts.title || '장소 · 주소 선택';
    var searchInput = document.getElementById('naver-picker-search');
    var initial = String(opts.initialQuery || '').trim();
    if (searchInput) searchInput.value = initial;

    backdrop.classList.remove('hidden');
    requestAnimationFrame(function () {
      backdrop.classList.add('is-open');
    });

    var baseLat = (opts.lat != null) ? opts.lat : 36.8195;
    var baseLng = (opts.lng != null) ? opts.lng : 127.1563;
    renderMapCenter(baseLat, baseLng, initial || '천안');

    if (initial.length >= 2) {
      performSearch(initial);
    } else {
      var list = document.getElementById('naver-picker-results');
      if (list) list.innerHTML = '<div class="naver-picker-empty">장소나 주소를 검색하면 지도에 위치가 표시돼요.</div>';
    }

    setTimeout(function () {
      if (searchInput) {
        try { searchInput.focus({ preventScroll: true }); } catch (_e) { searchInput.focus(); }
      }
    }, 180);
  };

  global.closeNaverPlacePicker = closePicker;
})(window);
