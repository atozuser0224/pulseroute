(function (global) {
  'use strict';

  var CHEONAN_NODES = {
    '대학 캠퍼스': { lat: 36.8336, lng: 127.1792 },
    '신부동 터미널': { lat: 36.8195, lng: 127.1565 },
    '천안역': { lat: 36.8100, lng: 127.1465 },
    '집 앞 헬스장': { lat: 36.8280, lng: 127.1420 }
  };

  var naverLoaded = false;
  var naverInstance = null;
  var leafletLoading = false;
  var leafletCallbacks = [];
  var leafletMap = null;
  var leafletContainer = null;
  var leafletLayers = null;
  var selectedLegIndex = 0;
  var selectedCardIndex = 0;
  var activeMapMode = null;
  var lastRenderedRoute = null;
  var lastRenderedBlocks = [];
  var lastRenderedConfig = null;
  var naverControlsBound = false;

  function openNaverDirections(routeInfo) {
    var origin = (routeInfo && routeInfo.origin) || '대학 캠퍼스';
    var dest = (routeInfo && routeInfo.destination) || '천안역';
    var mode = (routeInfo && routeInfo.mode) || 'TRANSIT';
    var oCoord = routeInfo && routeInfo.origin_coord;
    var dCoord = routeInfo && routeInfo.dest_coord;
    var naverMode = mode === 'TAXI' ? 'car' : mode === 'WALK' ? 'walk' : 'public';
    if (oCoord && dCoord && oCoord.lat && dCoord.lat) {
      var nmapUrl =
        'nmap://route/' + naverMode +
        '?slat=' + oCoord.lat + '&slng=' + oCoord.lng + '&sname=' + encodeURIComponent(origin) +
        '&dlat=' + dCoord.lat + '&dlng=' + dCoord.lng + '&dname=' + encodeURIComponent(dest) +
        '&appname=com.pulseroute.app';
      var webUrl = 'https://map.naver.com/p/search/' + encodeURIComponent(dest);
      var opened = global.open(nmapUrl, '_blank');
      if (!opened) global.location.href = webUrl;
    } else {
      global.open('https://map.naver.com/p/search/' + encodeURIComponent(dest), '_blank');
    }
  }

  function applyModeOverride(routeInfo, modeOverride) {
    if (!routeInfo || !modeOverride || routeInfo.mode === modeOverride) return routeInfo;
    var baseMins = Number(routeInfo.duration_minutes) || 25;
    var dist = Number(routeInfo.distance_km) || 3.5;
    var newMins = baseMins;
    if (modeOverride === 'TAXI') {
      newMins = Math.max(8, Math.round(dist * 3.8));
    } else if (modeOverride === 'WALK') {
      newMins = Math.max(12, Math.round(dist * 15));
    } else {
      newMins = Math.max(14, Math.round(dist * 6.8));
    }
    return Object.assign({}, routeInfo, { mode: modeOverride, duration_minutes: newMins });
  }

  function bindNaverControls() {
    if (naverControlsBound) return;
    naverControlsBound = true;
    var tabs = document.querySelectorAll('[data-map-mode]');
    tabs.forEach(function (btn) {
      btn.addEventListener('click', function () {
        activeMapMode = btn.getAttribute('data-map-mode');
        renderRoute(lastRenderedRoute, lastRenderedBlocks, lastRenderedConfig);
      });
    });
    var swapBtn = document.getElementById('btn-swap-route');
    if (swapBtn) {
      swapBtn.addEventListener('click', function () {
        if (!lastRenderedRoute) return;
        var swapped = Object.assign({}, lastRenderedRoute, {
          origin: lastRenderedRoute.destination,
          destination: lastRenderedRoute.origin,
          origin_coord: lastRenderedRoute.dest_coord,
          dest_coord: lastRenderedRoute.origin_coord
        });
        renderRoute(swapped, lastRenderedBlocks, lastRenderedConfig);
      });
    }
    var openBtn = document.getElementById('btn-open-naver-map');
    if (openBtn) {
      openBtn.addEventListener('click', function () {
        openNaverDirections(lastRenderedRoute);
      });
    }
    var recenterBtn = document.getElementById('btn-nmap-recenter');
    if (recenterBtn) {
      recenterBtn.addEventListener('click', function () {
        renderRoute(lastRenderedRoute, lastRenderedBlocks, lastRenderedConfig);
      });
    }
    var previewBtn = document.getElementById('btn-nmap-preview');
    if (previewBtn) {
      previewBtn.addEventListener('click', function () {
        if (leafletMap) {
          leafletMap.setZoom(Math.min(16, leafletMap.getZoom() + 1), { animate: true });
        }
      });
    }
  }

  function updateNaverPanel(activeRoute) {
    var originEl = document.getElementById('route-origin-label');
    var destEl = document.getElementById('route-dest-label');
    var cardsEl = document.getElementById('nmap-route-cards');

    var mode = (activeRoute && activeRoute.mode) || 'TRANSIT';
    document.querySelectorAll('[data-map-mode]').forEach(function (btn) {
      btn.classList.toggle('is-active', btn.getAttribute('data-map-mode') === mode);
    });

    if (activeRoute && activeRoute.origin && activeRoute.destination) {
      var dist = Number(activeRoute.distance_km || 3.5);
      var mins = Number(activeRoute.duration_minutes) || 20;
      var transitMins = mode === 'TRANSIT' ? mins : Math.max(14, Math.round(dist * 6.8));
      var taxiMins = mode === 'TAXI' ? mins : Math.max(8, Math.round(dist * 3.8));
      var walkMins = mode === 'WALK' ? mins : Math.max(12, Math.round(dist * 15));

      var tLbl = document.querySelector('[data-mode-lbl="TRANSIT"]');
      var xLbl = document.querySelector('[data-mode-lbl="TAXI"]');
      var wLbl = document.querySelector('[data-mode-lbl="WALK"]');
      if (tLbl) tLbl.textContent = transitMins + '분';
      if (xLbl) xLbl.textContent = taxiMins + '분';
      if (wLbl) wLbl.textContent = walkMins + '분';

      if (originEl) originEl.textContent = activeRoute.origin;
      if (destEl) destEl.textContent = activeRoute.destination;

      if (cardsEl) {
        var options = [
          { tag: '추천', mins: mins, sub: dist.toFixed(1) + 'km · ' + (mode === 'TAXI' ? '택시 최단' : mode === 'WALK' ? '큰길 우선' : '최적 환승'), pct: 82 },
          { tag: '빠른길', mins: Math.max(6, mins - 3), sub: (dist * 0.95).toFixed(1) + 'km · 신호 최소', pct: 64 },
          { tag: '여유경로', mins: mins + 5, sub: (dist * 1.08).toFixed(1) + 'km · 도보 적음', pct: 48 }
        ];
        cardsEl.innerHTML = options.map(function (opt, idx) {
          return (
            '<button type="button" class="nmap-route-card' + (idx === selectedCardIndex ? ' is-active' : '') + '" data-card-idx="' + idx + '">' +
              '<span class="nmap-card-tag">' + opt.tag + '</span>' +
              '<span class="nmap-card-mins">' + opt.mins + '분</span>' +
              '<span class="nmap-card-sub">' + opt.sub + '</span>' +
              '<div class="nmap-card-spark"><div class="nmap-card-spark-fill" style="width:' + opt.pct + '%"></div></div>' +
            '</button>'
          );
        }).join('');
        cardsEl.querySelectorAll('[data-card-idx]').forEach(function (cardBtn) {
          cardBtn.addEventListener('click', function () {
            selectedCardIndex = parseInt(cardBtn.getAttribute('data-card-idx'), 10) || 0;
            updateNaverPanel(activeRoute);
          });
        });
      }
    } else {
      if (originEl) originEl.textContent = '현재 위치';
      if (destEl) destEl.textContent = '다음 목적지';
      if (cardsEl) cardsEl.innerHTML = '';
    }
  }

  function escSvg(value) {
    return String(value || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function resolveKey(name) {
    if (!name) return null;
    if (CHEONAN_NODES[name]) return name;
    var keys = Object.keys(CHEONAN_NODES);
    for (var i = 0; i < keys.length; i++) {
      if (name.indexOf(keys[i]) !== -1 || keys[i].indexOf(name) !== -1) {
        return keys[i];
      }
    }
    return null;
  }

  function loadLeaflet(callback) {
    if (global.L && global.L.map) {
      callback(true);
      return;
    }
    leafletCallbacks.push(callback);
    if (leafletLoading) return;
    leafletLoading = true;
    var script = document.createElement('script');
    script.src = 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.js';
    script.crossOrigin = '';
    script.onload = function () {
      leafletLoading = false;
      var callbacks = leafletCallbacks.slice();
      leafletCallbacks = [];
      callbacks.forEach(function (cb) { cb(!!(global.L && global.L.map)); });
    };
    script.onerror = function () {
      leafletLoading = false;
      var callbacks = leafletCallbacks.slice();
      leafletCallbacks = [];
      callbacks.forEach(function (cb) { cb(false); });
    };
    document.head.appendChild(script);
  }

  function routeCoords(routeInfo, blocks) {
    if (routeInfo && Array.isArray(routeInfo.path) && routeInfo.path.length >= 2) {
      return routeInfo.path.map(function (point) {
        return [Number(point[0]), Number(point[1])];
      });
    }
    if (routeInfo && routeInfo.origin_coord && routeInfo.dest_coord) {
      return [
        [Number(routeInfo.origin_coord.lat), Number(routeInfo.origin_coord.lng)],
        [Number(routeInfo.dest_coord.lat), Number(routeInfo.dest_coord.lng)]
      ];
    }
    return [];
  }

  function drawLeaflet(container, routeInfo, scheduleBlocks, config) {
    var L = global.L;
    if (!L) {
      renderSvgMap(container, routeInfo, scheduleBlocks);
      return;
    }
    if (!leafletMap || leafletContainer !== container) {
      container.innerHTML = '';
      leafletMap = L.map(container, {
        zoomControl: false,
        attributionControl: false,
        preferCanvas: true
      }).setView([36.8205, 127.1585], 14);
      L.tileLayer('https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png', {
        maxZoom: 19,
        subdomains: 'abcd'
      }).addTo(leafletMap);
      leafletLayers = L.layerGroup().addTo(leafletMap);
      leafletContainer = container;
    }
    leafletLayers.clearLayers();

    var isTaxi = routeInfo && routeInfo.mode === 'TAXI';
    var isWalk = routeInfo && routeInfo.mode === 'WALK';
    var color = isTaxi ? '#FF5A36' : isWalk ? '#0E7355' : '#1F4BFF';
    var coords = routeCoords(routeInfo, scheduleBlocks);
    var bounds = [];

    var location = (routeInfo && routeInfo.origin === '현재 위치' && routeInfo.origin_coord)
      ? { lat: Number(routeInfo.origin_coord.lat), lng: Number(routeInfo.origin_coord.lng) }
      : null;
    if (location && location.lat != null && location.lng != null) {
      var here = [Number(location.lat), Number(location.lng)];
      L.circleMarker(here, {
        radius: 7,
        color: '#FFFFFF',
        weight: 3,
        fillColor: '#0E7355',
        fillOpacity: 1
      }).addTo(leafletLayers).bindTooltip('현재 위치', { direction: 'top' });
      bounds.push(here);
    }

    if (coords.length >= 2) {
      // Soft halo under route line
      L.polyline(coords, {
        color: '#FFFFFF',
        weight: 9,
        opacity: 0.85,
        lineJoin: 'round'
      }).addTo(leafletLayers);
      L.polyline(coords, {
        color: color,
        weight: 5,
        opacity: 0.95,
        dashArray: isTaxi ? null : '9 7',
        lineJoin: 'round'
      }).addTo(leafletLayers);

      var start = coords[0];
      var end = coords[coords.length - 1];
      var mid = coords[Math.floor(coords.length / 2)];
      var mins = (routeInfo && routeInfo.duration_minutes) || 25;

      L.circleMarker(start, {
        radius: 7,
        color: '#03C75A',
        weight: 3,
        fillColor: '#FFFFFF',
        fillOpacity: 1
      }).addTo(leafletLayers).bindTooltip('출발', {
        permanent: true,
        direction: 'top',
        offset: [0, -8],
        className: 'nmap-pin-tip is-origin'
      });

      L.circleMarker(mid, {
        radius: 1,
        opacity: 0,
        fillOpacity: 0
      }).addTo(leafletLayers).bindTooltip('추천 ' + mins + '분', {
        permanent: true,
        direction: 'center',
        className: 'nmap-pin-tip is-eta'
      });

      L.circleMarker(end, {
        radius: 8,
        color: '#FFFFFF',
        weight: 3,
        fillColor: '#FF5A36',
        fillOpacity: 1
      }).addTo(leafletLayers).bindTooltip('도착', {
        permanent: true,
        direction: 'bottom',
        offset: [0, 8],
        className: 'nmap-pin-tip is-dest'
      });

      bounds.push(start, end);
    } else if (scheduleBlocks && scheduleBlocks.length) {
      scheduleBlocks.forEach(function (block) {
        if (block.flexibility === 'TRAVEL' || block.lat == null || block.lng == null) return;
        var point = [Number(block.lat), Number(block.lng)];
        L.circleMarker(point, {
          radius: 6,
          color: '#FFFFFF',
          weight: 2.5,
          fillColor: '#17140F',
          fillOpacity: 0.95
        }).addTo(leafletLayers).bindTooltip(block.title, { permanent: true, direction: 'top' });
        bounds.push(point);
      });
    }

    setTimeout(function () {
      if (!leafletMap || leafletContainer !== container) return;
      leafletMap.invalidateSize();
      if (bounds.length === 1) {
        leafletMap.setView(bounds[0], 15);
      } else if (bounds.length > 1) {
        leafletMap.fitBounds(bounds, { padding: [44, 44], maxZoom: 15 });
      }
    }, 50);

    var titleEl = document.getElementById('route-detail-title');
    var subEl = document.getElementById('route-detail-sub');
    if (!titleEl || !subEl) return;
    if (routeInfo && routeInfo.summary) {
      titleEl.textContent = routeInfo.summary;
      var sourceLabel = {
        naver_live: '네이버 실시간 경로',
        osrm_live: 'OpenStreetMap 실시간 경로',
        mock: '천안 로컬 경로 테이블',
        mock_gps: 'GPS 기준 추정 경로'
      }[routeInfo.source] || routeInfo.source || '경로';
      subEl.textContent = (isTaxi ? '택시' : '대중교통') + ' 기준 · ' + sourceLabel + ' · OSM 지도';
    } else {
      titleEl.textContent = '현재 위치 주변 일정';
      subEl.textContent = 'GPS 위치와 오늘 일정이 OSM 지도에 표시됩니다.';
    }
  }

  function renderSvgMap(container, routeInfo, blocks) {
    var originName = (routeInfo && routeInfo.origin) || '대학 캠퍼스';
    var destName = (routeInfo && routeInfo.destination) || '천안역';
    var mode = (routeInfo && routeInfo.mode) || 'TRANSIT';
    var oCoord = (routeInfo && routeInfo.origin_coord) || CHEONAN_NODES[resolveKey(originName) || '대학 캠퍼스'];
    var dCoord = (routeInfo && routeInfo.dest_coord) || CHEONAN_NODES[resolveKey(destName) || '천안역'];
    var all = Object.keys(CHEONAN_NODES).map(function (key) {
      return { name: key, lat: CHEONAN_NODES[key].lat, lng: CHEONAN_NODES[key].lng };
    });
    all.push({ name: originName, lat: Number(oCoord.lat), lng: Number(oCoord.lng) });
    all.push({ name: destName, lat: Number(dCoord.lat), lng: Number(dCoord.lng) });
    var lats = all.map(function (node) { return node.lat; });
    var lngs = all.map(function (node) { return node.lng; });
    var minLat = Math.min.apply(null, lats) - 0.006;
    var maxLat = Math.max.apply(null, lats) + 0.006;
    var minLng = Math.min.apply(null, lngs) - 0.006;
    var maxLng = Math.max.apply(null, lngs) + 0.006;
    function project(lat, lng) {
      var x = ((lng - minLng) / (maxLng - minLng)) * 320;
      var y = ((maxLat - lat) / (maxLat - minLat)) * 280;
      return [Math.round(x), Math.round(y)];
    }
    var o = project(Number(oCoord.lat), Number(oCoord.lng));
    var d = project(Number(dCoord.lat), Number(dCoord.lng));
    var isTaxi = mode === 'TAXI';
    var strokeColor = isTaxi ? '#FF5A36' : '#1F4BFF';

    var nodesHtml = '';
    all.forEach(function (node) {
      if (node.name === originName || node.name === destName) return;
      var p = project(node.lat, node.lng);
      nodesHtml += '<circle cx="' + p[0] + '" cy="' + p[1] + '" r="4" fill="#FFFFFF" stroke="#B0A697" stroke-width="1.5" />';
    });

    container.innerHTML =
      '<svg viewBox="0 0 320 280" width="100%" height="100%" preserveAspectRatio="xMidYMid slice" style="display:block;">' +
      '<rect width="320" height="280" fill="#F4EFE5" />' +
      '<path d="M0 70 H320 M0 140 H320 M0 210 H320 M80 0 V280 M160 0 V280 M240 0 V280" stroke="#E7DFD2" stroke-width="1" />' +
      '<path d="M20 230 Q145 180 300 62" stroke="#E2D9CA" stroke-width="10" fill="none" stroke-linecap="round" />' +
      '<path d="M40 90 Q150 135 280 215" stroke="#E8E0D3" stroke-width="7" fill="none" stroke-linecap="round" />' +
      '<path d="M' + o[0] + ' ' + o[1] + ' Q' + Math.round((o[0] + d[0]) / 2) + ' ' + (Math.round((o[1] + d[1]) / 2) - 14) + ' ' + d[0] + ' ' + d[1] + '" stroke="' + strokeColor + '" stroke-width="2.6" ' + (isTaxi ? '' : 'stroke-dasharray="6 4"') + ' fill="none" stroke-linecap="round" />' +
      nodesHtml +
      '<circle cx="' + o[0] + '" cy="' + o[1] + '" r="7" fill="#FFFFFF" stroke="#17140F" stroke-width="2.5" />' +
      '<circle cx="' + d[0] + '" cy="' + d[1] + '" r="7.5" fill="' + strokeColor + '" />' +
      '<text x="' + o[0] + '" y="' + (o[1] - 10) + '" text-anchor="middle" font-size="10" font-weight="700" fill="#17140F">' + escSvg(originName) + '</text>' +
      '<text x="' + d[0] + '" y="' + (d[1] - 10) + '" text-anchor="middle" font-size="10" font-weight="700" fill="' + strokeColor + '">' + escSvg(destName) + '</text>' +
      '</svg>';

    var titleEl = document.getElementById('route-detail-title');
    var subEl = document.getElementById('route-detail-sub');
    if (titleEl && subEl) {
      if (routeInfo && routeInfo.summary) {
        titleEl.textContent = routeInfo.summary;
        subEl.textContent = (isTaxi ? '택시' : '대중교통') + ' 기준 · ' + (routeInfo.source === 'naver_live' ? '네이버 실시간 경로' : '추정 경로') + ' (지도 오프라인)';
      } else {
        titleEl.textContent = '오늘 예정 이동 (' + (blocks ? blocks.length : 0) + '건)';
        subEl.textContent = '지도 타일을 불러오지 못해 로컬 스케치로 표시합니다.';
      }
    }
  }

  function renderNaverLive(container, routeInfo, clientId) {
    function draw() {
      var o = (routeInfo && routeInfo.origin_coord) || { lat: 36.8336, lng: 127.1792 };
      var d = (routeInfo && routeInfo.dest_coord) || { lat: 36.8195, lng: 127.1565 };
      var center = new global.naver.maps.LatLng((o.lat + d.lat) / 2, (o.lng + d.lng) / 2);
      if (!naverInstance) {
        naverInstance = new global.naver.maps.Map(container, { center: center, zoom: 13 });
      } else {
        naverInstance.setCenter(center);
      }
      new global.naver.maps.Marker({ position: new global.naver.maps.LatLng(o.lat, o.lng), map: naverInstance });
      new global.naver.maps.Marker({ position: new global.naver.maps.LatLng(d.lat, d.lng), map: naverInstance });
    }

    if (naverLoaded && global.naver && global.naver.maps) {
      draw();
      return;
    }
    var script = document.createElement('script');
    script.src = 'https://oapi.map.naver.com/openapi/v3/maps.js?ncpKeyId=' + encodeURIComponent(clientId);
    script.onload = function () {
      naverLoaded = true;
      draw();
    };
    script.onerror = function () {
      renderSvgMap(container, routeInfo, []);
    };
    document.head.appendChild(script);
  }

  function buildLegs(routeInfo, scheduleBlocks, config) {
    var legs = [];
    if (routeInfo && routeInfo.origin && routeInfo.destination) {
      legs.push(routeInfo);
    }
    var blocks = (scheduleBlocks || []).slice().filter(function (block) {
      return block.flexibility !== 'TRAVEL';
    });
    if (config && config.today) {
      var sameDay = blocks.filter(function (block) { return block.date === config.today; });
      if (sameDay.length) blocks = sameDay;
    }
    blocks.sort(function (a, b) { return String(a.start_time).localeCompare(String(b.start_time)); });
    var activeMode = (config && config.active_profile && config.active_profile.preferred_transport === 'TAXI_ALLOWED') ? 'TAXI' : 'TRANSIT';
    for (var i = 0; i < blocks.length - 1; i++) {
      var cur = blocks[i];
      var nxt = blocks[i + 1];
      if (!cur.location_name || !nxt.location_name || cur.location_name === nxt.location_name) continue;
      if (routeInfo && routeInfo.origin === cur.location_name && routeInfo.destination === nxt.location_name) continue;
      var s = new Date(cur.end_time);
      var e = new Date(nxt.start_time);
      var dur = Math.max(10, Math.round((e - s) / 60000) || 20);
      legs.push({
        origin: cur.location_name,
        destination: nxt.location_name,
        origin_coord: { lat: cur.lat || 36.8336, lng: cur.lng || 127.1792 },
        dest_coord: { lat: nxt.lat || 36.8195, lng: nxt.lng || 127.1565 },
        duration_minutes: dur,
        distance_km: 3.4,
        mode: activeMode,
        source: 'schedule',
        summary: cur.title + ' 후 ' + nxt.title + ' 이동'
      });
    }
    return legs;
  }

  function renderLegsBar(legs, scheduleBlocks, config) {
    var legsRow = document.getElementById('route-legs');
    if (!legsRow) return;
    legsRow.innerHTML = '';
    if (legs.length <= 1) {
      legsRow.classList.add('hidden');
      return;
    }
    legsRow.classList.remove('hidden');
    legs.forEach(function (leg, idx) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'route-leg-btn' + (idx === selectedLegIndex ? ' is-active' : '');
      btn.textContent = leg.origin + ' → ' + leg.destination;
      btn.addEventListener('click', function () {
        selectedLegIndex = idx;
        renderRoute(leg, scheduleBlocks, config, legs);
      });
      legsRow.appendChild(btn);
    });
  }

  function renderRoute(routeInfo, scheduleBlocks, config, prebuiltLegs) {
    bindNaverControls();
    var pathEl = document.getElementById('route-meta-path');
    var statEl = document.getElementById('route-meta-stat');
    var container = document.getElementById('map-canvas');
    if (!container) return;

    var legs = prebuiltLegs || buildLegs(routeInfo, scheduleBlocks, config);
    if (!prebuiltLegs) selectedLegIndex = 0;
    if (selectedLegIndex >= legs.length) selectedLegIndex = 0;
    var activeRoute = prebuiltLegs ? routeInfo : (legs[selectedLegIndex] || routeInfo);
    if (activeMapMode && activeRoute) {
      activeRoute = applyModeOverride(activeRoute, activeMapMode);
    }

    lastRenderedRoute = activeRoute;
    lastRenderedBlocks = scheduleBlocks || [];
    lastRenderedConfig = config;

    renderLegsBar(legs, scheduleBlocks, config);
    updateNaverPanel(activeRoute);

    if (activeRoute && activeRoute.origin && activeRoute.destination) {
      var modeTxt = activeRoute.mode === 'TAXI' ? '택시' : activeRoute.mode === 'WALK' ? '도보' : '대중교통';
      if (pathEl) pathEl.textContent = activeRoute.origin + ' → ' + activeRoute.destination;
      if (statEl) statEl.textContent = modeTxt + ' ' + activeRoute.duration_minutes + '분 · ' + Number(activeRoute.distance_km).toFixed(1) + 'km';
    } else {
      if (pathEl) pathEl.textContent = '현재 위치 기준 경로';
      if (statEl) statEl.textContent = 'GPS · OSM';
    }

    if (config && config.has_ncp_key && config.ncp_client_id && config.routing_mode === 'naver') {
      renderNaverLive(container, activeRoute, config.ncp_client_id);
      return;
    }

    loadLeaflet(function (ok) {
      if (!ok) {
        renderSvgMap(container, activeRoute, scheduleBlocks);
        return;
      }
      drawLeaflet(container, activeRoute, scheduleBlocks, config);
    });
  }

  function focusLocation(locName, scheduleBlocks, config) {
    var legs = buildLegs(null, scheduleBlocks, config);
    var idx = 0;
    for (var i = 0; i < legs.length; i++) {
      if (legs[i].destination === locName || legs[i].origin === locName) {
        idx = i;
        break;
      }
    }
    selectedLegIndex = idx;
    renderRoute(legs[idx] || null, scheduleBlocks, config, legs);
  }

  function invalidate() {
    if (leafletMap) {
      setTimeout(function () { leafletMap.invalidateSize(); }, 30);
    }
  }

  global.PulseMap = {
    renderRoute: renderRoute,
    focusLocation: focusLocation,
    invalidate: invalidate
  };
})(window);
