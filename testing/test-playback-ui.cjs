// Run: node testing/test-playback-ui.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

async function scenario(mode) {
  const listeners = new Map();
  const decoder = {
    duration: 60, videoWidth: 1280, videoHeight: 720, loads: 0,
    addEventListener(name, callback) { listeners.set(name, callback); },
    removeAttribute(name) { delete this[name]; },
    load() { this.loads++; },
  };
  const mainEvents = new Map();
  const player = {
    src: '/video/', currentTime: 0, paused: true, hidden: true,
    dataset: {previewSource: '/video/'},
    addEventListener(name, callback) { mainEvents.set(name, callback); },
  };
  const row = {
    dataset: {videoCheck: '/availability/'},
    querySelector(selector) {
      if (selector === '[data-video-message]') return {};
      return selector === '[data-library-preview]' ? null : player;
    },
    querySelectorAll() { return [player]; },
  };
  const timers = new Map();
  const context = {
    document: {
      querySelectorAll() { return [row]; },
      getElementById(id) { return id === 'downloaded-video' ? player : {}; },
      createElement(tag) {
        if (tag === 'video') return decoder;
        return {getContext() { return {drawImage() {}}; }, toDataURL() { return 'data:image/jpeg;preview'; }};
      },
    },
    window: {addEventListener() {}},
    setTimeout(callback) { timers.set(1, callback); return 1; },
    clearTimeout(id) { timers.delete(id); },
    fetch: async () => ({ok: true, json: async () => ({state: 'available', message: 'OK'})}),
  };
  context.document.getElementById = id => id === 'downloaded-video' ? player : null;
  vm.runInNewContext(fs.readFileSync('coordinator/API/static/API/playback.js', 'utf8'), context);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(player.hidden, false);
  assert.equal(player.src, '/video/');
  listeners.get('loadedmetadata')();
  assert.equal(decoder.currentTime, 1);
  assert.equal(player.currentTime, 0, 'Preview must not seek the playable video');
  if (mode === 'success') {
    listeners.get('seeked')();
    assert.equal(player.poster, 'data:image/jpeg;preview');
  } else if (mode === 'error') {
    listeners.get('error')();
    assert.equal(player.poster, undefined);
  } else {
    player.paused = false;
    mainEvents.get('play')();
    listeners.get('seeked')();
    assert.equal(player.poster, undefined, 'Preview must stop when playback begins');
  }
  assert.equal(player.src, '/video/');
  assert.equal(player.currentTime, 0);
  assert.equal(decoder.src, undefined, 'Decoder must release the media connection');
  assert.equal(timers.size, 0);
}

async function libraryScenario() {
  const decoders = [], watched = [];
  let intersect;
  const containers = Array.from({length: 3}, () => {
    const placeholder = {};
    const image = {tagName: 'IMG', hidden: true, dataset: {previewSource: '/video/'},
      getAttribute(name) { return this[name]; }};
    const container = {querySelector(selector) { return selector === 'img' ? image : placeholder; }};
    image.parentElement = container;
    return container;
  });
  const rows = containers.map(container => ({
    dataset: {videoCheck: '/availability/'},
    querySelector(selector) { return selector === '[data-video-message]' ? {} : selector === '[data-library-preview]' ? container : null; },
    querySelectorAll() { return []; },
  }));
  const context = {
    document: {
      querySelectorAll() { return rows; }, getElementById() { return null; },
      createElement(tag) {
        if (tag === 'canvas') return {getContext() { return {drawImage() {}}; }, toDataURL() { return 'data:image/jpeg;thumbnail'; }};
        const decoder = {duration: 60, videoWidth: 640, videoHeight: 360, events: {},
          addEventListener(name, fn) { this.events[name] = fn; }, removeAttribute(name) { delete this[name]; }, load() {}};
        decoders.push(decoder);
        return decoder;
      },
    },
    IntersectionObserver: class {
      constructor(callback) { intersect = callback; }
      observe(container) { watched.push(container); } unobserve() {}
    },
    window: {addEventListener() {}}, setTimeout() { return 1; }, clearTimeout() {},
    fetch: async () => ({ok: true, json: async () => ({state: 'available', message: 'OK'})}),
  };
  vm.runInNewContext(fs.readFileSync('coordinator/API/static/API/playback.js', 'utf8'), context);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(watched.length, 3);
  assert.equal(decoders.length, 0, 'Offscreen rows must not load media');
  intersect(containers.map(target => ({isIntersecting: true, target})));
  assert.equal(decoders.length, 2, 'The first two previews start without waiting for each other');
  decoders[1].events.loadedmetadata();
  decoders[1].events.seeked();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(decoders.length, 3, 'A free slot can start the next preview while the first is still pending');
  for (let index = 0; index < 3; index++) {
    if (index !== 1) {
      decoders[index].events.loadedmetadata();
      decoders[index].events.seeked();
    }
    await new Promise(resolve => setImmediate(resolve));
    const image = containers[index].querySelector('img');
    assert.equal(image.src, 'data:image/jpeg;thumbnail');
    assert.equal(image.hidden, false);
  }
}

(async () => {
  for (const mode of ['success', 'error', 'play']) await scenario(mode);
  await libraryScenario();
  console.log('Playback UI: card preview and bounded parallel library thumbnails passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
