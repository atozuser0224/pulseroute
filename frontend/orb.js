/**
 * PulseRoute 3D Voice Orb (ported from Lambda VoiceOrbMaterial + VoiceOrbController + orb-motion).
 *
 * Exposes `window.PulseOrb = { init, setOrbState, getState, triggerReaction }`
 * while preserving full compatibility with `#orb-stage` and `#orb-state-label`.
 */
(function (global) {
  'use strict';

  var BASE_PARAMS = {
    noiseScale: 2.05,
    noiseStrength: 0.085,
    waveAmplitude: 0.055,
    noiseSpeed: 0.65,
    coreIntensity: 0.24,
    coreMovement: 0.62,
    rim: 0.22,
    specular: 0.28,
    glow: 0.06,
    refraction: 0.018
  };

  // Lambda sky-cobalt palette is the signature default; task outcomes shift pigment gently.
  var STATE_CONFIG = {
    IDLE: {
      label: '하루',
      listen: 0.0,
      think: 0.0,
      speak: 0.0,
      morph: 0.0,
      noiseStrength: 0.085,
      waveAmplitude: 0.055,
      noiseSpeed: 0.65,
      coreIntensity: 0.24,
      coreMovement: 0.62,
      rim: 0.22,
      glow: 0.06,
      skyBot: [0.72, 0.92, 1.0],
      skyTop: [0.83, 0.966, 1.0],
      poolTop: [0.14, 0.57, 0.96],
      poolBot: [0.001, 0.16, 0.87],
      rimTint: [0.11, 0.25, 0.31]
    },
    THINKING: {
      label: '동선 계산 중',
      listen: 0.18,
      think: 1.0,
      speak: 0.0,
      morph: 0.35,
      noiseStrength: 0.125,
      waveAmplitude: 0.082,
      noiseSpeed: 1.25,
      coreIntensity: 0.34,
      coreMovement: 0.95,
      rim: 0.28,
      glow: 0.10,
      skyBot: [0.74, 0.93, 1.0],
      skyTop: [0.86, 0.98, 1.0],
      poolTop: [0.12, 0.60, 0.98],
      poolBot: [0.005, 0.20, 0.92],
      rimTint: [0.14, 0.30, 0.38]
    },
    STREAMING: {
      label: '응답 생성 중',
      listen: 0.10,
      think: 0.32,
      speak: 1.0,
      morph: 0.28,
      noiseStrength: 0.115,
      waveAmplitude: 0.088,
      noiseSpeed: 1.15,
      coreIntensity: 0.32,
      coreMovement: 0.85,
      rim: 0.26,
      glow: 0.09,
      skyBot: [0.73, 0.93, 1.0],
      skyTop: [0.85, 0.975, 1.0],
      poolTop: [0.15, 0.62, 0.98],
      poolBot: [0.008, 0.18, 0.90],
      rimTint: [0.14, 0.29, 0.36]
    },
    ACTION_PROPOSED: {
      label: '변경 제안',
      listen: 0.42,
      think: 0.24,
      speak: 0.18,
      morph: 0.18,
      noiseStrength: 0.105,
      waveAmplitude: 0.072,
      noiseSpeed: 0.92,
      coreIntensity: 0.30,
      coreMovement: 0.78,
      rim: 0.24,
      glow: 0.08,
      skyBot: [0.98, 0.90, 0.72],
      skyTop: [1.0, 0.96, 0.84],
      poolTop: [0.95, 0.58, 0.16],
      poolBot: [0.82, 0.34, 0.03],
      rimTint: [0.34, 0.22, 0.10]
    },
    SILENT: {
      label: '하루',
      listen: 0.0,
      think: 0.0,
      speak: 0.0,
      morph: 0.0,
      noiseStrength: 0.028,
      waveAmplitude: 0.015,
      noiseSpeed: 0.15,
      coreIntensity: 0.15,
      coreMovement: 0.22,
      rim: 0.12,
      glow: 0.022,
      skyBot: [0.80, 0.88, 0.96],
      skyTop: [0.88, 0.94, 0.99],
      poolTop: [0.36, 0.49, 0.68],
      poolBot: [0.18, 0.27, 0.44],
      rimTint: [0.16, 0.22, 0.30]
    },
    NO_CHANGE: {
      label: '하루',
      listen: 0.0,
      think: 0.0,
      speak: 0.0,
      morph: 0.0,
      noiseStrength: 0.028,
      waveAmplitude: 0.015,
      noiseSpeed: 0.15,
      coreIntensity: 0.15,
      coreMovement: 0.22,
      rim: 0.12,
      glow: 0.022,
      skyBot: [0.80, 0.88, 0.96],
      skyTop: [0.88, 0.94, 0.99],
      poolTop: [0.36, 0.49, 0.68],
      poolBot: [0.18, 0.27, 0.44],
      rimTint: [0.16, 0.22, 0.30]
    },
    HOLD: {
      label: '정보 확인 필요',
      listen: 0.65,
      think: 0.15,
      speak: 0.0,
      morph: 0.20,
      noiseStrength: 0.041,
      waveAmplitude: 0.024,
      noiseSpeed: 0.26,
      coreIntensity: 0.22,
      coreMovement: 0.36,
      rim: 0.17,
      glow: 0.05,
      skyBot: [0.97, 0.91, 0.74],
      skyTop: [1.0, 0.96, 0.86],
      poolTop: [0.92, 0.56, 0.18],
      poolBot: [0.76, 0.33, 0.05],
      rimTint: [0.32, 0.22, 0.10]
    },
    APPROVED: {
      label: '반영 완료',
      listen: 0.0,
      think: 0.0,
      speak: 0.25,
      morph: 0.14,
      noiseStrength: 0.040,
      waveAmplitude: 0.024,
      noiseSpeed: 0.24,
      coreIntensity: 0.22,
      coreMovement: 0.34,
      rim: 0.16,
      glow: 0.045,
      skyBot: [0.76, 0.96, 0.88],
      skyTop: [0.88, 0.99, 0.94],
      poolTop: [0.14, 0.76, 0.58],
      poolBot: [0.02, 0.48, 0.36],
      rimTint: [0.10, 0.30, 0.24]
    },
    REJECTED: {
      label: '기존 유지',
      listen: 0.0,
      think: 0.0,
      speak: 0.0,
      morph: 0.05,
      noiseStrength: 0.032,
      waveAmplitude: 0.017,
      noiseSpeed: 0.18,
      coreIntensity: 0.17,
      coreMovement: 0.26,
      rim: 0.13,
      glow: 0.03,
      skyBot: [0.98, 0.85, 0.87],
      skyTop: [1.0, 0.93, 0.94],
      poolTop: [0.90, 0.34, 0.42],
      poolBot: [0.68, 0.14, 0.22],
      rimTint: [0.30, 0.14, 0.18]
    }
  };

  var GLSL_NOISE = [
    'float valueNoise(vec3 p) {',
    '  vec3 cell = floor(p);',
    '  vec3 local = p - cell;',
    '  vec3 f = local * local * (3.0 - 2.0 * local);',
    '  float n000 = fract(sin(dot(cell + vec3(0.0, 0.0, 0.0), vec3(127.1, 311.7, 74.7))) * 43758.5453);',
    '  float n100 = fract(sin(dot(cell + vec3(1.0, 0.0, 0.0), vec3(127.1, 311.7, 74.7))) * 43758.5453);',
    '  float n010 = fract(sin(dot(cell + vec3(0.0, 1.0, 0.0), vec3(127.1, 311.7, 74.7))) * 43758.5453);',
    '  float n110 = fract(sin(dot(cell + vec3(1.0, 1.0, 0.0), vec3(127.1, 311.7, 74.7))) * 43758.5453);',
    '  float n001 = fract(sin(dot(cell + vec3(0.0, 0.0, 1.0), vec3(127.1, 311.7, 74.7))) * 43758.5453);',
    '  float n101 = fract(sin(dot(cell + vec3(1.0, 0.0, 1.0), vec3(127.1, 311.7, 74.7))) * 43758.5453);',
    '  float n011 = fract(sin(dot(cell + vec3(0.0, 1.0, 1.0), vec3(127.1, 311.7, 74.7))) * 43758.5453);',
    '  float n111 = fract(sin(dot(cell + vec3(1.0, 1.0, 1.0), vec3(127.1, 311.7, 74.7))) * 43758.5453);',
    '  float nx00 = mix(n000, n100, f.x);',
    '  float nx10 = mix(n010, n110, f.x);',
    '  float nx01 = mix(n001, n101, f.x);',
    '  float nx11 = mix(n011, n111, f.x);',
    '  float nxy0 = mix(nx00, nx10, f.y);',
    '  float nxy1 = mix(nx01, nx11, f.y);',
    '  return mix(nxy0, nxy1, f.z);',
    '}',
    'float fbm(vec3 p) {',
    '  float a = valueNoise(p) * 0.55;',
    '  float b = valueNoise(p * 2.03 + vec3(9.2, 4.1, 7.8)) * 0.29;',
    '  float c = valueNoise(p * 4.07 + vec3(3.7, 8.3, 1.9)) * 0.16;',
    '  return a + b + c;',
    '}',
    'float warpedFluid(vec3 p, float time, float speed) {',
    '  float warpA = fbm(p * 0.91 + vec3(time * speed, time * -0.07, 1.7));',
    '  float warpB = fbm(p * 1.17 + vec3(5.3, time * speed * -0.72, time * 0.11));',
    '  vec3 warped = p + vec3((warpA - 0.5) * 1.05, (warpB - 0.5) * 0.83, (warpA - warpB) * 0.55);',
    '  return fbm(warped);',
    '}'
  ].join('\n');

  var VERTEX_SHADER = [
    'uniform float uTime;',
    'uniform float uNoiseScale;',
    'uniform float uNoiseStrength;',
    'uniform float uWaveAmp;',
    'uniform float uNoiseSpeed;',
    'uniform float uPoke;',
    'uniform float uVortex;',
    'varying vec3 vLocalPos;',
    'varying vec3 vLocalNormal;',
    GLSL_NOISE,
    'vec3 swirlVec(vec3 p, float amt) {',
    '  float r = length(p.xy);',
    '  float ang = amt * (3.2 - r * 1.4);',
    '  float c = cos(ang);',
    '  float s = sin(ang);',
    '  return vec3(p.x * c - p.y * s, p.x * s + p.y * c, p.z);',
    '}',
    'float evalDisp(vec3 p) {',
    '  vec3 sp = uVortex > 0.001 ? swirlVec(p, uVortex * 1.8) : p;',
    '  float slow = warpedFluid(sp * uNoiseScale * 0.58 + vec3(4.7, 1.2, 8.5), uTime, uNoiseSpeed + uVortex * 1.6);',
    '  float detail = fbm(sp * uNoiseScale * 1.35 + vec3(7.4, uTime * (uNoiseSpeed + uVortex) * -0.75, 2.6));',
    '  float slosh = sin(sp.y * 3.4 + uTime * (1.8 + uNoiseSpeed * 1.6)) * cos(sp.x * 2.9 - uTime * 1.45) * 0.55;',
    '  float slosh2 = sin(sp.z * 3.8 - uTime * 2.1 + sp.x * 2.2) * 0.32;',
    '  float spiral = sin(atan(p.y, p.x) * 3.0 + length(p.xy) * 7.0 - uTime * 10.0) * uVortex * 0.075;',
    '  float pokeRipple = sin(length(p.xy) * 8.0 - uTime * 12.0) * uPoke * 0.085;',
    '  return (slow - 0.5) * uWaveAmp * 2.6 + (detail - 0.5) * uNoiseStrength * 1.15 + (slosh + slosh2) * uWaveAmp * 1.25 + spiral + pokeRipple;',
    '}',
    'void main() {',
    '  vec3 p = position;',
    '  float d = evalDisp(p);',
    '  vec3 displaced = p + normal * d;',
    '  float eps = 0.04;',
    '  float dx = evalDisp(p + vec3(eps, 0.0, 0.0)) - d;',
    '  float dy = evalDisp(p + vec3(0.0, eps, 0.0)) - d;',
    '  vec3 perturbed = normalize(normal - vec3(dx, dy, 0.0) * 1.8);',
    '  vLocalPos = uVortex > 0.001 ? swirlVec(displaced, uVortex * 2.4) : displaced;',
    '  vLocalNormal = normalize(normalMatrix * perturbed);',
    '  gl_Position = projectionMatrix * modelViewMatrix * vec4(displaced, 1.0);',
    '}'
  ].join('\n');

  var FRAGMENT_SHADER = [
    'uniform float uTime;',
    'uniform float uNoiseScale;',
    'uniform float uNoiseSpeed;',
    'uniform float uCoreIntensity;',
    'uniform float uCoreMove;',
    'uniform float uRim;',
    'uniform float uSpecular;',
    'uniform float uGlow;',
    'uniform float uRefraction;',
    'uniform float uAudio;',
    'uniform float uThink;',
    'uniform float uSpeak;',
    'uniform float uGazeX;',
    'uniform float uGazeY;',
    'uniform vec3 uSkyBot;',
    'uniform vec3 uSkyTop;',
    'uniform vec3 uPoolTop;',
    'uniform vec3 uPoolBot;',
    'uniform vec3 uRimTint;',
    'varying vec3 vLocalPos;',
    'varying vec3 vLocalNormal;',
    GLSL_NOISE,
    'void main() {',
    '  vec3 p = vLocalPos;',
    '  vec3 n = normalize(vLocalNormal);',
    '  float flow = warpedFluid(p * uNoiseScale + vec3(2.8, 1.1, 4.7), uTime, uNoiseSpeed);',
    '  float counterflow = warpedFluid(p * 1.44 + vec3(8.6, 2.3, 0.5), uTime * 0.61, uNoiseSpeed * -0.72);',
    '  float waterline = -0.1 + p.x * 0.19 + (flow - 0.5) * 0.72 + (counterflow - 0.5) * 0.28;',
    '  float lowerPool = smoothstep(waterline - 0.38, waterline + 0.34, -p.y);',
    '  float depth = smoothstep(0.05, 0.89, -p.y);',
    '  vec3 sky = mix(uSkyBot, uSkyTop, smoothstep(-0.2, 0.72, p.y));',
    '  vec3 blue = mix(uPoolTop, uPoolBot, depth);',
    '  vec3 interior = mix(sky, blue, lowerPool);',
    '  float cloud = smoothstep(0.5, 0.71, counterflow) * smoothstep(-0.48, 0.29, p.y) * 0.13;',
    '  vec3 center = vec3(',
    '    sin(uTime * uCoreMove) * 0.16 + uGazeX * 0.34,',
    '    sin(uTime * uCoreMove * 0.67) * 0.13 + 0.1 + uGazeY * 0.28,',
    '    0.72',
    '  );',
    '  vec3 coreDelta = p - center;',
    '  float core = exp(dot(coreDelta, coreDelta) * -5.8) * uCoreIntensity * (1.0 + uThink * 0.22);',
    '  float axial = max(n.z, 0.0);',
    '  float fresnel = pow(max(1.0 - axial, 0.0001), 2.65) * uRim;',
    '  float specular = pow(max(dot(n, normalize(vec3(-0.48, 0.7, 0.54))), 0.0001), 7.5) * uSpecular * 0.36;',
    '  float upperHaze = smoothstep(0.02, 0.78, p.y) * 0.047;',
    '  float refraction = (flow - 0.5) * uRefraction * (1.0 - axial) * 0.35;',
    '  float outward = uSpeak * smoothstep(0.36, 0.92, length(p.xy)) * 0.024 * (0.5 + uAudio);',
    '  vec3 color = interior + vec3(1.0) * (core + cloud + specular + upperHaze + fresnel + refraction + outward) + uRimTint * uGlow * fresnel;',
    '  float alpha = clamp(smoothstep(0.01, 0.19, axial) * 0.965 + pow(max(1.0 - axial, 0.0001), 2.8) * uGlow, 0.0, 0.99);',
    '  gl_FragColor = vec4(color, alpha);',
    '}'
  ].join('\n');

  var currentStateKey = 'IDLE';
  var stateStageEl = null;
  var renderer = null;
  var fallbackCanvas = null;
  var uniforms = null;
  var orbMesh = null;
  var rafId = null;

  // Smooth spring controller state matching VoiceOrbController + orb-motion
  var spring = {
    listen: 0,
    think: 0,
    speak: 0,
    morph: 0,
    audio: 0,
    noiseStrength: BASE_PARAMS.noiseStrength,
    waveAmplitude: BASE_PARAMS.waveAmplitude,
    noiseSpeed: BASE_PARAMS.noiseSpeed,
    coreIntensity: BASE_PARAMS.coreIntensity,
    coreMovement: BASE_PARAMS.coreMovement,
    rim: BASE_PARAMS.rim,
    glow: BASE_PARAMS.glow,
    skyBot: [0.72, 0.92, 1.0],
    skyTop: [0.83, 0.966, 1.0],
    poolTop: [0.14, 0.57, 0.96],
    poolBot: [0.001, 0.16, 0.87],
    rimTint: [0.11, 0.25, 0.31]
  };

  var motion = {
    gazeX: 0,
    gazeY: 0,
    targetGazeX: 0,
    targetGazeY: 0,
    poke: 0,
    pokeVelocity: 0,
    bounce: 0,
    vortex: 0,
    vortexTarget: 0,
    vortexSpin: 0,
    lastPointerAt: 0
  };

  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  function lerp(a, b, t) {
    return a + (b - a) * t;
  }

  function lerpVec3(cur, target, t) {
    cur[0] += (target[0] - cur[0]) * t;
    cur[1] += (target[1] - cur[1]) * t;
    cur[2] += (target[2] - cur[2]) * t;
  }

  function updateCaption(stateKey, customCaption) {
    var el = document.getElementById('orb-state-label');
    if (!el) return;
    var cfg = STATE_CONFIG[stateKey] || STATE_CONFIG.IDLE;
    el.textContent = customCaption || cfg.label;
    el.setAttribute('data-state', stateKey);
  }

  function setOrbState(stateKey, customCaption) {
    var key = STATE_CONFIG[stateKey] ? stateKey : 'IDLE';
    if (key !== currentStateKey) {
      motion.pokeVelocity = Math.max(motion.pokeVelocity, 0.35);
    }
    currentStateKey = key;
    if (stateStageEl) {
      stateStageEl.setAttribute('data-orb-state', key);
    }
    updateCaption(key, customCaption);
  }

  function triggerReaction(type) {
    if (type === 'poke' || type === 'tap') {
      motion.pokeVelocity = 0.95;
      motion.bounce = 1.0;
    } else if (type === 'done') {
      motion.pokeVelocity = 0.6;
      motion.bounce = 0.8;
    }
  }

  function triggerVortex(intensity) {
    motion.vortexTarget = typeof intensity === 'number' ? intensity : 1.0;
    motion.pokeVelocity = Math.max(motion.pokeVelocity, 0.85);
    motion.bounce = 0.9;
  }

  function stepSpring(dt, nowSec) {
    var cfg = STATE_CONFIG[currentStateKey] || STATE_CONFIG.IDLE;
    var rate = Math.min(1, dt * 7.5);
    var colorRate = Math.min(1, dt * 6.0);

    spring.listen = lerp(spring.listen, cfg.listen, rate);
    spring.think = lerp(spring.think, cfg.think, rate);
    spring.speak = lerp(spring.speak, cfg.speak, rate);
    spring.morph = lerp(spring.morph, cfg.morph, rate);
    spring.noiseStrength = lerp(spring.noiseStrength, cfg.noiseStrength, rate);
    spring.waveAmplitude = lerp(spring.waveAmplitude, cfg.waveAmplitude, rate);
    spring.noiseSpeed = lerp(spring.noiseSpeed, cfg.noiseSpeed, rate);
    spring.coreIntensity = lerp(spring.coreIntensity, cfg.coreIntensity, rate);
    spring.coreMovement = lerp(spring.coreMovement, cfg.coreMovement, rate);
    spring.rim = lerp(spring.rim, cfg.rim, rate);
    spring.glow = lerp(spring.glow, cfg.glow, rate);

    var targetAudio = cfg.speak > 0.2 ? 0.35 + Math.sin(nowSec * 9.0) * 0.2 + Math.cos(nowSec * 14.3) * 0.12 : 0.0;
    spring.audio = lerp(spring.audio, targetAudio, Math.min(1, dt * 10));

    lerpVec3(spring.skyBot, cfg.skyBot, colorRate);
    lerpVec3(spring.skyTop, cfg.skyTop, colorRate);
    lerpVec3(spring.poolTop, cfg.poolTop, colorRate);
    lerpVec3(spring.poolBot, cfg.poolBot, colorRate);
    lerpVec3(spring.rimTint, cfg.rimTint, colorRate);

    // Gaze decay toward subtle idle scan if pointer inactive > 3s
    if (nowSec - motion.lastPointerAt > 3.2) {
      motion.targetGazeX = Math.sin(nowSec * 0.45) * 0.24;
      motion.targetGazeY = Math.cos(nowSec * 0.37) * 0.16;
    }
    motion.gazeX = lerp(motion.gazeX, motion.targetGazeX, Math.min(1, dt * 5.0));
    motion.gazeY = lerp(motion.gazeY, motion.targetGazeY, Math.min(1, dt * 5.0));

    // Squash / poke spring
    motion.pokeVelocity += (-motion.poke * 36 - motion.pokeVelocity * 6.5) * dt;
    motion.poke += motion.pokeVelocity * dt;
    motion.bounce = Math.max(0, motion.bounce - dt * 3.0);

    // Vortex swirl decay
    motion.vortex = lerp(motion.vortex, motion.vortexTarget, Math.min(1, dt * 9.0));
    motion.vortexTarget = Math.max(0, motion.vortexTarget - dt * 1.45);
    motion.vortexSpin += dt * (motion.vortex * 11.5);

    // Apply physical squash/tilt CSS on the host stage
    if (stateStageEl && stateStageEl.dataset.orbFlipping !== '1') {
      var breatheY = Math.sin(nowSec * 1.9) * (1.2 + spring.speak * 1.1);
      var sx = 1 + motion.poke * 0.09 - Math.sin(nowSec * 1.9) * 0.015;
      var sy = 1 - motion.poke * 0.09 + Math.sin(nowSec * 1.9) * 0.015;
      var tilt = motion.gazeX * 4.5 + motion.vortex * 24.0;
      stateStageEl.style.transform =
        'translate3d(' +
        (motion.gazeX * 1.8).toFixed(2) +
        'px, ' +
        (breatheY - motion.bounce * 3.0).toFixed(2) +
        'px, 0) scale(' +
        sx.toFixed(3) +
        ', ' +
        sy.toFixed(3) +
        ') rotate(' +
        tilt.toFixed(2) +
        'deg)';
    }
  }

  function bindPointerMotion(stageEl) {
    if (!global.document || stageEl.dataset.orbMotionBound === '1') return;
    stageEl.dataset.orbMotionBound = '1';

    var updateGaze = function (clientX, clientY) {
      var rect = stageEl.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      var cx = rect.left + rect.width * 0.5;
      var cy = rect.top + rect.height * 0.5;
      motion.targetGazeX = clamp((clientX - cx) / 140, -1, 1);
      motion.targetGazeY = clamp(-(clientY - cy) / 140, -1, 1);
      motion.lastPointerAt = performance.now() / 1000;
    };

    global.document.addEventListener(
      'pointermove',
      function (ev) {
        updateGaze(ev.clientX, ev.clientY);
      },
      { passive: true }
    );

    stageEl.addEventListener(
      'pointerdown',
      function () {
        triggerReaction('poke');
      },
      { passive: true }
    );
  }

  function initWebGL(stageEl, THREE) {
    var size = Math.max(stageEl.clientWidth || 54, stageEl.clientHeight || 54);
    renderer = new THREE.WebGLRenderer({
      alpha: true,
      antialias: true,
      powerPreference: 'high-performance'
    });
    renderer.setPixelRatio(Math.min(global.devicePixelRatio || 1, 2));
    renderer.setSize(size, size, false);
    renderer.setClearColor(0x000000, 0);
    renderer.domElement.className = 'orb-webgl-canvas';
    renderer.domElement.setAttribute('aria-hidden', 'true');
    renderer.domElement.style.width = '100%';
    renderer.domElement.style.height = '100%';
    renderer.domElement.style.display = 'block';

    stageEl.innerHTML = '';
    stageEl.appendChild(renderer.domElement);

    var scene = new THREE.Scene();
    var camera = new THREE.PerspectiveCamera(36, 1, 0.1, 20);
    camera.position.z = 3.55;

    var cfg = STATE_CONFIG[currentStateKey] || STATE_CONFIG.IDLE;
    uniforms = {
      uTime: { value: 0 },
      uNoiseScale: { value: BASE_PARAMS.noiseScale },
      uNoiseStrength: { value: cfg.noiseStrength },
      uWaveAmp: { value: cfg.waveAmplitude },
      uNoiseSpeed: { value: cfg.noiseSpeed },
      uPoke: { value: 0 },
      uVortex: { value: 0 },
      uCoreIntensity: { value: cfg.coreIntensity },
      uCoreMove: { value: cfg.coreMovement },
      uRim: { value: cfg.rim },
      uSpecular: { value: BASE_PARAMS.specular },
      uGlow: { value: cfg.glow },
      uRefraction: { value: BASE_PARAMS.refraction },
      uAudio: { value: 0 },
      uThink: { value: cfg.think },
      uSpeak: { value: cfg.speak },
      uGazeX: { value: 0 },
      uGazeY: { value: 0 },
      uSkyBot: { value: new THREE.Vector3(cfg.skyBot[0], cfg.skyBot[1], cfg.skyBot[2]) },
      uSkyTop: { value: new THREE.Vector3(cfg.skyTop[0], cfg.skyTop[1], cfg.skyTop[2]) },
      uPoolTop: { value: new THREE.Vector3(cfg.poolTop[0], cfg.poolTop[1], cfg.poolTop[2]) },
      uPoolBot: { value: new THREE.Vector3(cfg.poolBot[0], cfg.poolBot[1], cfg.poolBot[2]) },
      uRimTint: { value: new THREE.Vector3(cfg.rimTint[0], cfg.rimTint[1], cfg.rimTint[2]) }
    };

    var geometry = new THREE.SphereGeometry(1, 80, 56);
    var material = new THREE.ShaderMaterial({
      vertexShader: VERTEX_SHADER,
      fragmentShader: FRAGMENT_SHADER,
      uniforms: uniforms,
      transparent: true,
      depthTest: false,
      depthWrite: false
    });

    orbMesh = new THREE.Mesh(geometry, material);
    orbMesh.scale.setScalar(0.82);
    scene.add(orbMesh);

    var lastTime = performance.now() / 1000;
    function frame(nowMs) {
      rafId = global.requestAnimationFrame(frame);
      var nowSec = nowMs / 1000;
      var dt = Math.min(0.05, Math.max(0.001, nowSec - lastTime));
      lastTime = nowSec;

      stepSpring(dt, nowSec);

      uniforms.uTime.value = nowSec;
      uniforms.uNoiseStrength.value = spring.noiseStrength;
      uniforms.uWaveAmp.value = spring.waveAmplitude + motion.vortex * 0.045;
      uniforms.uNoiseSpeed.value = spring.noiseSpeed + motion.vortex * 1.4;
      uniforms.uPoke.value = Math.abs(motion.poke) + motion.bounce * 0.5;
      uniforms.uVortex.value = motion.vortex;
      uniforms.uCoreIntensity.value = spring.coreIntensity;
      uniforms.uCoreMove.value = spring.coreMovement;
      uniforms.uRim.value = spring.rim;
      uniforms.uGlow.value = spring.glow;
      uniforms.uAudio.value = spring.audio;
      uniforms.uThink.value = spring.think;
      uniforms.uSpeak.value = spring.speak;
      uniforms.uGazeX.value = motion.gazeX;
      uniforms.uGazeY.value = motion.gazeY;

      uniforms.uSkyBot.value.set(spring.skyBot[0], spring.skyBot[1], spring.skyBot[2]);
      uniforms.uSkyTop.value.set(spring.skyTop[0], spring.skyTop[1], spring.skyTop[2]);
      uniforms.uPoolTop.value.set(spring.poolTop[0], spring.poolTop[1], spring.poolTop[2]);
      uniforms.uPoolBot.value.set(spring.poolBot[0], spring.poolBot[1], spring.poolBot[2]);
      uniforms.uRimTint.value.set(spring.rimTint[0], spring.rimTint[1], spring.rimTint[2]);

      orbMesh.rotation.y = motion.gazeX * 0.24 + Math.sin(nowSec * 0.85) * 0.18 + motion.vortexSpin * 0.35;
      orbMesh.rotation.x = -motion.gazeY * 0.20 + Math.cos(nowSec * 0.72) * 0.14;
      orbMesh.rotation.z = Math.sin(nowSec * 0.55) * 0.10 + motion.vortexSpin;
      orbMesh.scale.setScalar(0.82 + spring.morph * 0.03 + spring.speak * 0.02);

      renderer.render(scene, camera);
    }

    if (rafId) global.cancelAnimationFrame(rafId);
    rafId = global.requestAnimationFrame(frame);
    return true;
  }

  function rgbCss(vec, alpha) {
    return (
      'rgba(' +
      Math.round(clamp(vec[0], 0, 1) * 255) +
      ',' +
      Math.round(clamp(vec[1], 0, 1) * 255) +
      ',' +
      Math.round(clamp(vec[2], 0, 1) * 255) +
      ',' +
      alpha +
      ')'
    );
  }

  function initFallback2D(stageEl) {
    var size = Math.max(stageEl.clientWidth || 54, stageEl.clientHeight || 54);
    var dpr = Math.min(global.devicePixelRatio || 1, 2);
    fallbackCanvas = document.createElement('canvas');
    fallbackCanvas.width = size * dpr;
    fallbackCanvas.height = size * dpr;
    fallbackCanvas.style.width = '100%';
    fallbackCanvas.style.height = '100%';
    fallbackCanvas.style.display = 'block';
    fallbackCanvas.setAttribute('aria-hidden', 'true');
    stageEl.innerHTML = '';
    stageEl.appendChild(fallbackCanvas);

    var ctx = fallbackCanvas.getContext('2d');
    var lastTime = performance.now() / 1000;

    function drawFallback(nowMs) {
      rafId = global.requestAnimationFrame(drawFallback);
      var nowSec = nowMs / 1000;
      var dt = Math.min(0.05, Math.max(0.001, nowSec - lastTime));
      lastTime = nowSec;
      stepSpring(dt, nowSec);

      var w = fallbackCanvas.width;
      var h = fallbackCanvas.height;
      var cx = w * 0.5;
      var cy = h * 0.5;
      var r = Math.min(w, h) * 0.445;

      ctx.clearRect(0, 0, w, h);
      ctx.save();
      ctx.beginPath();
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      ctx.clip();

      // Base sky-to-cobalt gradient matching Lambda --orb-fallback-gradient
      var grad = ctx.createRadialGradient(
        cx + Math.sin(nowSec * 0.55) * r * 0.14 + motion.gazeX * r * 0.25,
        cy - r * 0.42 + motion.gazeY * r * 0.2,
        r * 0.08,
        cx,
        cy + r * 0.16,
        r * 1.1
      );
      grad.addColorStop(0.0, rgbCss(spring.skyTop, 0.98));
      grad.addColorStop(0.38, rgbCss(spring.skyBot, 0.95));
      grad.addColorStop(0.72, rgbCss(spring.poolTop, 0.96));
      grad.addColorStop(1.0, rgbCss(spring.poolBot, 0.99));
      ctx.fillStyle = grad;
      ctx.fillRect(0, 0, w, h);

      // Luminous bright core
      var coreX = cx + (Math.sin(nowSec * spring.coreMovement) * 0.16 + motion.gazeX * 0.34) * r;
      var coreY = cy - (Math.sin(nowSec * spring.coreMovement * 0.67) * 0.13 + 0.1 + motion.gazeY * 0.28) * r;
      var coreGrad = ctx.createRadialGradient(coreX, coreY, 0, coreX, coreY, r * 0.52);
      coreGrad.addColorStop(0, 'rgba(255,255,255,0.62)');
      coreGrad.addColorStop(1, 'rgba(255,255,255,0)');
      ctx.fillStyle = coreGrad;
      ctx.fillRect(0, 0, w, h);

      // Fresnel inner rim highlight
      ctx.strokeStyle = 'rgba(255,255,255,0.34)';
      ctx.lineWidth = Math.max(1.5, r * 0.06);
      ctx.beginPath();
      ctx.arc(cx, cy, r - ctx.lineWidth * 0.5, 0, Math.PI * 2);
      ctx.stroke();

      ctx.restore();
    }

    if (rafId) global.cancelAnimationFrame(rafId);
    rafId = global.requestAnimationFrame(drawFallback);
  }

  function init(stageEl) {
    var target = stageEl || document.getElementById('orb-stage');
    if (!target) return;
    stateStageEl = target;
    target.setAttribute('data-orb-state', currentStateKey);
    bindPointerMotion(target);
    updateCaption(currentStateKey);

    var THREE = global.THREE;
    if (THREE) {
      try {
        if (initWebGL(target, THREE)) return;
      } catch (err) {
        // Fallback smoothly to 2D canvas if WebGL context cannot be acquired
      }
    }
    initFallback2D(target);
  }

  global.PulseOrb = {
    init: init,
    setOrbState: setOrbState,
    triggerReaction: triggerReaction,
    triggerVortex: triggerVortex,
    setVortexDrag: function (amt) {
      motion.vortexTarget = clamp(amt, 0, 1.2);
    },
    getState: function () {
      return currentStateKey;
    }
  };
})(window);
