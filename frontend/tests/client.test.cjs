const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {setImmediate: tick} = require('node:timers/promises');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../public/app.js'), 'utf8');
const viewport = {left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600};

class Element extends EventTarget {
  constructor(tagName, value = '') {
    super();
    this.tagName = tagName;
    this.value = value;
    this.children = [];
    this.dataset = {};
    this.scrollHeight = this.clientHeight = this.scrollTop = 0;
  }

  setAttribute(key, value) { this[key] = value; }
  get options() { return this.children; }
  get firstChild() { return this; }
  get textContent() { return this.text ?? this.children.map((child) => child.textContent).join(''); }
  set textContent(value) { this.text = value; this.children = []; }
  getBoundingClientRect() { return viewport; }
  append(...children) {
    for (const child of children) child.parent = this;
    this.children.push(...children);
  }

  replaceChildren(...children) {
    this.children = [];
    this.append(...children);
  }

  remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); }
  querySelector(tag) { return this.querySelectorAll(tag)[0]; }
  querySelectorAll(tag) { return this.children.filter((child) => child.tagName === tag); }
}

const options = {allowed: ['it', 'vi'], panes: ['it', 'en', 'vi'], lock: null, mode: 'live'};

function snapshot(revision, state = 'listening', details = {}) {
  return {
    revision, state, run: state === 'idle' ? null : 'demo-run', source: 'demo', options,
    detail: '', paragraphs: [], draft: null, export: null, ...details,
  };
}

function browser() {
  const nodes = Object.fromEntries([
    'source', 'allowed', 'panes', 'lock', 'mode', 'device', 'debug', 'action', 'status',
    'message', 'error', 'source-note', 'refresh-sources', 'export', 'board',
  ].map((id) => [id, new Element(id)]));
  nodes.allowed.append(...['it', 'en', 'vi'].map((lang) => new Element('input', lang)));
  nodes.panes.append(...['it', 'vi'].map((lang) => new Element('input', lang)));
  nodes.status.append(new Element('span'));

  const document = new EventTarget();
  let captionRect = viewport;
  const ranges = [];
  document.visibilityState = 'visible';
  document.getElementById = (id) => nodes[id];
  document.createElement = (tag) => new Element(tag);
  document.createRange = () => {
    const range = {};
    return {
      setStart(node, offset) { range.text = node.textContent; range.start = offset; },
      setEnd(node, offset) { range.end = offset; },
      getClientRects() { ranges.push(range); return [captionRect]; },
    };
  };
  const window = new EventTarget();
  window.innerWidth = 800;
  window.innerHeight = 600;
  const calls = [];
  const responses = [];
  const frames = [];
  let stream;
  vm.runInNewContext(script, {
    document,
    window,
    crypto: {randomUUID: () => 'c023ae10-7fc2-4fc1-9a74-ad62d89b088b'},
    requestAnimationFrame: (handler) => frames.push(handler),
    EventSource: class {
      constructor(url) {
        assert.equal(url, '/api/events');
        stream = this;
      }
    },
    fetch: (url, init) => {
      calls.push({url, body: init && JSON.parse(init.body)});
      return new Promise((resolve, reject) => responses.push({
        respond(data, status) {
          resolve({ok: status >= 200 && status < 300, status, json: async () => data});
        },
        reject,
      }));
    },
  });

  return {
    nodes, calls, stream, ranges,
    frame() { for (const callback of frames.splice(0)) callback(); },
    visibility(visibility) {
      document.visibilityState = visibility;
      document.dispatchEvent(new Event('visibilitychange'));
    },
    captionInView(inView) {
      captionRect = inView ? viewport : {...viewport, top: 800, bottom: 1400};
      window.dispatchEvent(new Event('scroll'));
    },
    async respond(body, status = 200) {
      assert.ok(responses.length, 'responds to a pending request');
      responses.shift().respond(body, status);
      await tick();
    },
    async reject() {
      assert.ok(responses.length, 'rejects a pending request');
      responses.shift().reject(new TypeError('Network request failed'));
      await tick();
    },
    publish(state) { stream.onmessage({data: JSON.stringify(state)}); },
    change(node, value) {
      assert.equal(node.disabled, false);
      if (typeof value === 'boolean') node.checked = value;
      else node.value = value;
      node.dispatchEvent(new Event('change'));
    },
    shortcut(digit) {
      const event = new Event('keydown', {cancelable: true});
      Object.assign(event, {altKey: true, key: digit, code: `Digit${digit}`});
      return !document.dispatchEvent(event);
    },
    click(node) {
      assert.equal(node.disabled, false);
      node.dispatchEvent(new Event('click'));
    },
    captions(lang) {
      const pane = nodes.board.children.find((child) => child.dataset.lang === lang);
      return pane.children[1].children.slice(1).map((row) => row.children.map((part) => part.textContent));
    },
  };
}

const demoAndRecording = [
  {id: 'demo', label: 'Guided demo · scripted captions'},
  {id: 'clip:en', label: 'Accented English sample'},
];
const sources = {
  sources: [
    ...demoAndRecording,
    {id: 'pulse:mic', label: 'Microphone / input · Local microphone'},
  ],
};

function startStream(client, state) {
  client.stream.onopen();
  client.publish(state);
}

test('starts using local setup after idle updates and stops with a downloadable transcript', async () => {
  const client = browser();
  const {nodes, calls} = client;
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  assert.match(nodes['source-note'].textContent, /scripted captions/);
  assert.deepEqual(nodes.board.children.map((pane) => pane.dataset.lang), ['it', 'en', 'vi']);
  const [italian, english, vietnamese] = nodes.allowed.children;
  assert.equal(english.disabled, true);
  client.change(vietnamese, false);
  assert.equal(italian.disabled, true);
  client.change(english, true);
  client.change(nodes.source, 'clip:en');
  assert.match(nodes['source-note'].textContent, /local speech recognition/);
  assert.equal(client.shortcut('2'), true);
  client.change(nodes.panes.children[0], false);
  client.change(nodes.mode, 'hybrid');
  client.change(nodes.device, 'cpu');
  client.change(nodes.debug, true);

  client.publish(snapshot(1, 'idle'));
  assert.equal(nodes.lock.value, 'en');
  assert.deepEqual(nodes.board.children.filter((pane) => !pane.hidden).map((pane) => pane.dataset.lang), ['en', 'vi']);
  client.click(nodes.action);
  const chosen = {allowed: ['it', 'en'], panes: ['en', 'vi'], lock: 'en', mode: 'hybrid'};
  assert.deepEqual(calls.at(-1), {
    url: '/api/start', body: {...chosen, source: 'clip:en', device: 'cpu', debug: true},
  });
  const active = {options: chosen, source: 'clip:en'};
  await client.respond(snapshot(2, 'loading', active));
  assert.equal(nodes.source.disabled, true);
  assert.equal(nodes.action.textContent, 'Stop meeting');
  client.click(nodes.action);
  assert.deepEqual(calls.at(-1), {url: '/api/stop', body: {run: 'demo-run'}});
  await client.respond(snapshot(3, 'stopping', active));
  assert.equal(nodes.action.disabled, true);
  client.publish(snapshot(4, 'finished', {...active, detail: 'Transcript saved', export: 'meetings/demo-run/transcript.md'}));
  assert.equal(nodes.export.hidden, false);
  assert.equal(nodes.export.download, 'demo-run-transcript.md');
  assert.equal(nodes.action.textContent, 'Start meeting');
});

test('uses the active meeting options and resumes after a request error and a disconnected stream', async () => {
  const client = browser();
  const {nodes, calls, stream} = client;
  await client.respond({error: 'Unavailable'}, 503);
  const chosen = {allowed: ['vi', 'it'], panes: ['en', 'vi'], lock: 'vi', mode: 'hybrid'};
  const active = {options: chosen, source: 'pulse:mic'};
  startStream(client, snapshot(5, 'listening', active));
  assert.equal(nodes.source.value, 'pulse:mic');
  assert.equal(nodes.mode.value, 'hybrid');
  assert.equal(nodes.lock.value, 'vi');
  assert.equal(nodes['refresh-sources'].hidden, false);
  client.click(nodes['refresh-sources']);
  await client.respond(sources);
  assert.equal(nodes['refresh-sources'].hidden, true);

  assert.equal(client.shortcut('2'), true);
  assert.deepEqual(calls.at(-1), {
    url: '/api/config', body: {...chosen, lock: 'it', run: 'demo-run'},
  });
  await client.respond({error: 'Try the lock again.'}, 400);
  assert.equal(nodes.error.hidden, false);
  assert.equal(nodes.lock.value, 'vi');
  assert.equal(client.shortcut('2'), true);
  await client.respond(snapshot(6, 'listening', {...active, options: {...chosen, lock: 'it'}}));
  assert.equal(nodes.error.hidden, true);
  assert.equal(nodes.lock.value, 'it');

  assert.equal(client.shortcut('0'), true);
  client.publish(snapshot(8, 'listening', {...active, options: {...chosen, lock: null, mode: 'live'}}));
  await client.respond(snapshot(7, 'listening', {...active, options: {...chosen, lock: null}}));
  assert.equal(nodes.mode.value, 'live');
  assert.equal(nodes.lock.value, '');
  stream.onerror();
  assert.match(nodes.status.textContent, /Reconnecting/);
  assert.equal(nodes.action.disabled, true);
  startStream(client, snapshot(1, 'listening', {...active, run: 'new-run'}));
  await client.respond(sources);
  assert.equal(nodes.status.textContent, 'Listening');
  assert.equal(nodes.action.disabled, false);
  assert.equal(nodes.lock.value, 'vi');
});

test('can use the demo and a recording with a device warning and start with the recovered speaker monitor', async () => {
  const client = browser();
  const {nodes, calls} = client;
  const warning = 'Audio devices unavailable. Check PulseAudio or PipeWire and pactl.';
  const refresh = nodes['refresh-sources'];
  await client.respond({sources: demoAndRecording, warning});
  startStream(client, snapshot(0, 'idle'));
  assert.match(nodes['source-note'].textContent, /Audio devices unavailable/);
  assert.equal(refresh.hidden, false);
  assert.equal(nodes.source.value, 'demo');
  assert.equal(nodes.action.disabled, false);
  client.change(nodes.source, 'clip:en');
  client.click(nodes.action);
  assert.equal(calls.at(-1).url, '/api/start');
  assert.equal(calls.at(-1).body.source, 'clip:en');
  await client.respond(snapshot(1, 'listening', {source: 'clip:en'}));
  client.publish(snapshot(2, 'finished', {source: 'clip:en'}));

  client.click(refresh);
  assert.deepEqual(calls.at(-1), {url: '/api/sources', body: undefined});
  assert.equal(refresh.disabled, true);
  const monitor = {id: 'pulse:headset.monitor', label: 'Speaker monitor · Headset'};
  await client.respond({sources: [...demoAndRecording, monitor], warning: null});
  assert.doesNotMatch(nodes['source-note'].textContent, /Audio devices unavailable/);
  assert.equal(nodes.source.value, 'clip:en');
  assert.ok(nodes.source.options.some((option) => option.value === monitor.id));
  client.change(nodes.source, monitor.id);
  client.click(nodes.action);
  assert.equal(calls.at(-1).url, '/api/start');
  assert.equal(calls.at(-1).body.source, monitor.id);
});

test('finds a newly connected microphone after healthy discovery and preserves setup', async () => {
  const client = browser();
  const {nodes, calls} = client;
  await client.respond({sources: demoAndRecording, warning: null});
  startStream(client, snapshot(0, 'idle'));
  client.change(nodes.source, 'clip:en');
  const [, english, vietnamese] = nodes.allowed.children;
  client.change(vietnamese, false);
  client.change(english, true);
  client.change(nodes.panes.children[0], false);
  client.change(nodes.lock, 'en');
  client.change(nodes.mode, 'hybrid');
  client.change(nodes.device, 'cpu');
  client.change(nodes.debug, true);

  assert.equal(nodes['refresh-sources'].hidden, false);
  client.click(nodes['refresh-sources']);
  await client.respond(sources);
  assert.equal(nodes.source.value, 'clip:en');
  assert.ok(nodes.source.options.some((option) => option.value === 'pulse:mic'));
  client.change(nodes.source, 'pulse:mic');
  client.click(nodes.action);
  assert.deepEqual(calls.at(-1), {
    url: '/api/start',
    body: {source: 'pulse:mic', allowed: ['it', 'en'], panes: ['en', 'vi'], lock: 'en',
      mode: 'hybrid', device: 'cpu', debug: true},
  });
});

test('uses the available source displayed after the selected microphone disappears during setup', async () => {
  const client = browser();
  const {nodes, calls} = client;
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  client.change(nodes.source, 'pulse:mic');
  client.click(nodes['refresh-sources']);
  await client.respond({sources: demoAndRecording, warning: null});
  assert.equal(nodes.source.value, 'demo');
  assert.ok(nodes.source.options.every((option) => option.value !== 'pulse:mic'));
  assert.ok(calls.every(({url}) => url === '/api/sources'));
  client.click(nodes.action);
  assert.equal(calls.at(-1).url, '/api/start');
  assert.equal(calls.at(-1).body.source, 'demo');
});

test('keeps the active source during an in-flight refresh and falls back after the meeting finishes', async () => {
  const client = browser();
  const {nodes, calls} = client;
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  client.change(nodes.source, 'pulse:mic');
  client.click(nodes['refresh-sources']);

  const paragraph = {lang: 'it', start: 0, texts: {it: 'Grazie.', en: 'Thank you.'}};
  const run = {source: 'pulse:mic', paragraphs: [paragraph]};
  client.publish(snapshot(1, 'listening', run));
  await client.respond({sources: demoAndRecording, warning: null});
  assert.equal(nodes.source.value, 'pulse:mic');
  assert.equal(nodes.source.disabled, true);
  assert.equal(nodes.action.textContent, 'Stop meeting');

  client.publish(snapshot(2, 'finished', {...run, export: 'meetings/demo-run/transcript.md'}));
  assert.equal(nodes.source.value, 'demo');
  assert.equal(nodes.export.hidden, false);
  assert.deepEqual(client.captions('en'), [['Translated · IT', 'Thank you.', '']]);
  assert.match(nodes['source-note'].textContent, /displayed captions used local speech recognition/);
  assert.ok(calls.every(({url}) => url === '/api/sources'));
  client.click(nodes.action);
  assert.equal(calls.at(-1).url, '/api/start');
  assert.equal(calls.at(-1).body.source, 'demo');
});

test('loads a saved real meeting on a fresh page and keeps its source clear when preparing the next meeting', async () => {
  const client = browser();
  const {nodes} = client;
  await client.respond(sources);
  const saved = snapshot(3, 'finished', {
    source: 'clip:en', options: {...options, panes: ['en']}, export: 'meetings/demo-run/transcript.md',
  });
  startStream(client, saved);
  assert.equal(nodes.source.value, 'clip:en');
  assert.equal(nodes.export.hidden, false);
  assert.match(nodes['source-note'].textContent, /local speech recognition/);
  assert.deepEqual(nodes.board.children.filter((pane) => !pane.hidden).map((pane) => pane.dataset.lang), ['en']);
  client.change(nodes.source, 'demo');
  client.publish(saved);
  assert.equal(nodes.source.value, 'demo');
  assert.match(nodes['source-note'].textContent, /displayed captions used local speech recognition/);
  assert.match(nodes['source-note'].textContent, /scripted demo|scripted captions/);
});

test('revises a whole draft and groups speech after pauses and language switches', async () => {
  const client = browser();
  await client.respond(sources);
  const italianDraft = {lang: 'it', start: 0, texts: {it: 'Venerdì', en: 'Friday'}};
  startStream(client, snapshot(1, 'listening', {draft: italianDraft}));
  assert.deepEqual(client.captions('en'), [['Translated · IT', '', 'Friday']]);

  const corrected = {lang: 'it', start: 0, texts: {it: 'Giovedì'}};
  client.publish(snapshot(2, 'listening', {draft: corrected}));
  assert.deepEqual(client.captions('it'), [['Spoken · IT', '', 'Giovedì']]);
  assert.deepEqual(client.captions('en'), []);
  const italian = {...corrected, texts: {it: 'Giovedì.', en: 'Thursday.'}};
  client.publish(snapshot(3, 'listening', {paragraphs: [italian]}));

  const afterPause = {lang: 'it', start: 5, texts: {it: 'Alle nove.', en: 'At nine.'}};
  client.publish(snapshot(4, 'listening', {paragraphs: [italian], draft: afterPause}));
  assert.deepEqual(client.captions('en'), [['Translated · IT', 'Thursday.', ' At nine.']]);
  const longerItalian = {...italian, texts: {it: 'Giovedì. Alle nove.', en: 'Thursday. At nine.'}};
  const vietnameseDraft = {lang: 'vi', start: 9, texts: {vi: 'Được.', en: 'OK.'}};
  client.publish(snapshot(5, 'listening', {paragraphs: [longerItalian], draft: vietnameseDraft}));
  assert.deepEqual(client.captions('en'), [
    ['Translated · IT', 'Thursday. At nine.', ''], ['Translated · VI', '', 'OK.'],
  ]);
  const italianAgain = {lang: 'it', start: 11, texts: {it: 'A presto.', en: 'See you.'}};
  client.publish(snapshot(6, 'listening', {paragraphs: [longerItalian, vietnameseDraft], draft: italianAgain}));
  assert.deepEqual(client.captions('en'), [
    ['Translated · IT', 'Thursday. At nine.', ''],
    ['Translated · VI', 'OK.', ''],
    ['Translated · IT', '', 'See you.'],
  ]);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), []);
});

test('observes only English revisions painted on a visible, connected page', async () => {
  const client = browser();
  await client.respond(sources);
  const draft = {lang: 'it', start: 0, texts: {en: 'Friday'}};
  const paragraph = {lang: 'it', start: 0, texts: {en: '🎙 Thursday.'}};
  const draftMarker = {revision: 1, start: 0, end: 1, final: false, paragraph: null, offset: 0, length: 6};
  const finalMarker = {revision: 4, start: 0, end: 2, final: true, paragraph: 0, offset: 2, length: 9};
  const finished = snapshot(6, 'finished', {paragraphs: [paragraph], english_publications: [finalMarker]});

  startStream(client, snapshot(1, 'listening', {draft, english_publications: [draftMarker]}));
  client.frame();
  client.publish(snapshot(2, 'listening', {english_publications: []}));
  client.frame();
  assert.deepEqual(captionReceipts(client), []);

  client.visibility('hidden');
  client.publish(finished);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), []);

  client.stream.onerror();
  client.visibility('visible');
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), []);

  client.captionInView(false);
  startStream(client, finished);
  await client.respond(sources);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), []);

  client.captionInView(true);
  client.frame();
  assert.deepEqual(captionReceipts(client), []);
  client.frame();
  const receipt = {
    run: 'demo-run', revision: 4, page: 'c023ae10-7fc2-4fc1-9a74-ad62d89b088b',
  };
  assert.deepEqual(captionReceipts(client), [receipt]);
  assert.deepEqual(client.ranges.at(-1), {text: '🎙 Thursday.', start: 3, end: 12});
  await client.respond({accepted: true});
  assert.equal(client.nodes.error.hidden, true);
  assert.equal(client.nodes.action.disabled, false);
  client.publish(finished);
  client.visibility('hidden');
  client.visibility('visible');
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt]);
});

function captionSnapshot(revision, details) {
  return snapshot(revision, 'listening', {
    paragraphs: [{lang: 'it', start: 0, texts: {en: 'Thursday.'}}],
    english_publications: [{revision, start: 0, end: 1, final: true, paragraph: 0, offset: 0, length: 9}],
    ...details,
  });
}

function captionReceipts(client) {
  return client.calls.filter(({url}) => url === '/api/caption-observation').map(({body}) => body);
}

test('retries failed caption receipts after a later render or reconnect', async () => {
  const client = browser();
  await client.respond(sources);
  const caption = captionSnapshot(1);
  startStream(client, caption);
  client.frame();
  client.frame();
  const receipt = {run: 'demo-run', revision: 1, page: 'c023ae10-7fc2-4fc1-9a74-ad62d89b088b'};
  assert.deepEqual(captionReceipts(client), [receipt]);

  client.publish(caption);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt]);

  await client.reject();
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt]);
  assert.equal(client.nodes.error.hidden, true);
  assert.equal(client.nodes.action.disabled, false);
  assert.deepEqual(client.captions('en'), [['Translated · IT', 'Thursday.', '']]);

  client.visibility('hidden');
  client.publish(caption);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt]);
  client.captionInView(false);
  client.visibility('visible');
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt]);

  client.captionInView(true);
  client.publish(caption);
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt]);
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt, receipt]);
  await client.respond({error: 'Unavailable'}, 503);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt, receipt]);
  assert.equal(client.nodes.error.hidden, true);

  client.stream.onerror();
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt, receipt]);
  startStream(client, caption);
  await client.respond(sources);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt, receipt, receipt]);
  await client.respond({accepted: true});
  client.stream.onerror();
  startStream(client, caption);
  await client.respond(sources);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt, receipt, receipt]);
});

test('another caption painting does not drive a loop of failed receipt retries', async () => {
  const client = browser();
  await client.respond(sources);
  const first = captionSnapshot(1);
  startStream(client, first);
  client.frame();
  client.publish(captionSnapshot(2, {
    paragraphs: [{lang: 'it', start: 0, texts: {en: 'Thursday. In April.'}}],
    english_publications: [
      ...first.english_publications,
      {revision: 2, start: 1, end: 2, final: true, paragraph: 0, offset: 10, length: 9},
    ],
  }));
  client.frame();
  assert.deepEqual(captionReceipts(client).map(({revision}) => revision), [1]);
  await client.reject();

  client.frame();
  assert.deepEqual(captionReceipts(client).map(({revision}) => revision), [1, 2]);
  await client.respond({error: 'Unavailable'}, 503);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client).map(({revision}) => revision), [1, 2]);
});

test('a failed draft receipt is superseded by a later caption', async () => {
  const client = browser();
  await client.respond(sources);
  startStream(client, snapshot(1, 'listening', {
    draft: {lang: 'it', start: 0, texts: {en: 'Friday'}},
    english_publications: [
      {revision: 1, start: 0, end: 1, final: false, paragraph: null, offset: 0, length: 6},
    ],
  }));
  client.frame();
  client.frame();
  await client.reject();

  client.publish(captionSnapshot(2));
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client).map(({revision}) => revision), [1, 2]);
  await client.respond({accepted: true});
});

test('a late receipt response from an earlier run leaves the current run independent', async (t) => {
  for (const status of [200, 503]) {
    await t.test(`earlier run returns HTTP ${status}`, async () => {
      const client = browser();
      await client.respond(sources);
      startStream(client, captionSnapshot(1));
      client.frame();
      client.frame();
      const current = captionSnapshot(1, {run: 'new-run'});
      client.publish(current);
      client.frame();
      client.frame();
      const earlier = {run: 'demo-run', revision: 1, page: 'c023ae10-7fc2-4fc1-9a74-ad62d89b088b'};
      const receipt = {...earlier, run: 'new-run'};
      assert.deepEqual(captionReceipts(client), [earlier, receipt]);

      await client.respond(status === 200 ? {accepted: true} : {error: 'Unavailable'}, status);
      client.publish(current);
      client.frame();
      client.frame();
      assert.deepEqual(captionReceipts(client), [earlier, receipt]);

      await client.reject();
      client.publish(current);
      client.frame();
      client.frame();
      assert.deepEqual(captionReceipts(client), [earlier, receipt, receipt]);
      await client.respond({accepted: true});
    });
  }
});
